"""Reconcile original pending packets before changing capture context or taking new facts."""

import copy
import json

from xhs_platform.contracts.core import CoreError


def load_state(box, shard, device_id):
    policy = shard.get("payload_json", {}).get("detail_policy", "legacy_inline")
    if policy not in ("legacy_inline", "identity_only", "list_only"):
        raise CoreError("INVALID_DETAIL_POLICY", "validation")
    current = copy.deepcopy(shard["checkpoint_json"].get("handler_state", {}))
    saved = box.checkpoint(shard["id"], device_id)
    if saved:
        if str(saved["task_id"]) != str(shard["task_id"]):
            raise CoreError("ATTRIBUTION_MISMATCH")
        local = saved["checkpoint_json"].get("handler_state", {})
        if local:
            current = copy.deepcopy(local)
    # Both are owned checkpoint facts. Never let a lagging copy grant extra work.
    central = shard["checkpoint_json"].get("handler_state", {})
    if current.get("handled_retry_epoch", 0) == central.get("handled_retry_epoch", 0):
        for name, keys in (("budget", ("elapsed", "operations", "swipes")),
                           ("recovery", ("capture_count", "app_count"))):
            if central.get(name):
                local_value = current.setdefault(name, copy.deepcopy(central[name]))
                for key in keys:
                    if key in local_value or key in central[name]:
                        local_value[key] = max(local_value.get(key, 0), central[name].get(key, 0))
    authorization = shard["checkpoint_json"].get("handler_state", {}).get("retry_authorization", {})
    epoch = authorization.get("epoch", 0)
    if epoch > current.get("handled_retry_epoch", 0):
        if current.get("budget"):
            current.setdefault("budget_history", []).append(copy.deepcopy(current["budget"]))
        current.pop("budget", None)
        current["streak"] = 0
        current["errors_by_code"] = {}
        current["handled_retry_epoch"] = epoch
        current["retry_authorization"] = authorization
        if (
            policy != "legacy_inline"
            and current.get("list_stop_reason")
            in ("time_budget", "operation_budget", "swipe_budget")
            and len(shard["checkpoint_json"].get("confirmed_ids", []))
            < shard.get("payload_json", {}).get("target", 200)
        ):
            current["list_done"] = False
            current.pop("list_stop_reason", None)
        for item in current.get("seller_queue", {}).values():
            if item.get("status") in ("missing", "unverified"):
                item["status"] = "pending"
        # Requeue only failed detail items; successful fields/IDs remain confirmed.
        for gid, result in list(current.get("detail_results", {}).items()):
            if result.get("status") != "failed":
                continue
            for key, event in current.get("detail_sources", {}).items():
                row = next((r for r in event["payload"]["goods"] if r["goods_id"] == gid), None)
                if row:
                    current.setdefault("details", {})[gid] = {"row": row, "source": key}
                    current["detail_results"].pop(gid, None)
                    break
    policy = shard.get("payload_json", {}).get("detail_policy", "legacy_inline")
    if policy != "legacy_inline":
        current["schema_version"] = "goods-identity-checkpoint-1"
        current["detail_policy"] = policy
        current.setdefault("stage", "list")
        current.setdefault("seller_queue", {})
    if shard.get("payload_json", {}).get("goods_dedup_policy"):
        current["goods_dedup_policy"] = shard["payload_json"]["goods_dedup_policy"]
    current.setdefault("schema_version", "goods-checkpoint-1")
    current.setdefault("detail_results", {})
    current.setdefault("details", {})
    current.setdefault("detail_sources", {})
    current.setdefault("generation", 0)
    if current["generation"] or current.get("processed_pages"):
        current["repositioned"] = True
    return current


def recover_pending(pub):
    for packet in pub.box.pending(pub.lease.shard["id"]):
        body = json.loads(packet["payload_json"])
        path = "/shards/" + str(pub.lease.shard["id"])
        try:
            # The original authorization can still retrieve a committed, lost receipt.
            receipt = pub.center.request("POST", path + "/observations:batch", body)
        except CoreError as exc:
            if exc.error.category == "technical":
                raise
            if exc.error.code not in (
                "STALE_LEASE",
                "LEASE_EXPIRED",
                "TASK_NOT_WRITABLE",
                "STATE_TRANSITION_INVALID",
                "ATTRIBUTION_MISMATCH",
            ):
                pub.box.failed(packet["batch_key"], exc.error.code, True)
                raise
            rebound = pub.box.rebind(
                packet["batch_key"],
                pub.lease.agent_id,
                pub.lease.shard["attempt_id"],
                pub.lease.shard["lease_token"],
            )
            try:
                pub.center.request("POST", path + "/recover-upload", rebound)
                receipt = pub.center.request("POST", path + "/observations:batch", rebound)
            except CoreError as error:
                pub.box.failed(packet["batch_key"], error.error.code, True)
                raise
        pub.box.ack(packet["batch_key"], receipt)
        pub.state.update(last_committed_batch_key=packet["batch_key"],
                         last_committed_at=receipt.get("committed_at"),
                         last_receipt_id=receipt.get("receipt_id"))
    live = pub.lease.poll()
    pub.revision = live["checkpoint_revision"]
    pub.confirmed = set(live["checkpoint_json"].get("confirmed_ids", []))
    pub.sync_deduplicated(live["checkpoint_json"])
    pub.state["qualified_confirmed"] = len(pub.confirmed)
    pub.state["confirmed_ids"] = sorted(pub.confirmed)
    pub.state["ingest_totals"] = live.get("ingest_totals", {})
    pub.save()
    return live


def recovery_record(state):
    """Counters survive attempts/resume, and reset only with an authorized retry epoch."""
    epoch = state.get("handled_retry_epoch", 0)
    record = state.setdefault("recovery", {"epoch": epoch, "capture_count": 0, "app_count": 0})
    if record.get("epoch", 0) != epoch:
        record = state["recovery"] = {"epoch": epoch, "capture_count": 0, "app_count": 0}
    return record


def restart_app(pub, actions, budget, manager, reopen, reason):
    """One explicit lifecycle recovery; preserve facts, authorization and original budget."""
    import time
    record = recovery_record(pub.state)
    if record["app_count"] >= 1:
        raise CoreError("APP_RECOVERY_EXHAUSTED", "technical")
    pub.lease.on_renew = None
    pub.lease.check()
    record.update(app_count=record["app_count"]+1, status="pending", reason=reason)
    pub.save()
    recover_pending(pub)
    if manager:
        manager.stop()
    pub.state["repositioned"] = True
    actions.recovery_deadline = time.monotonic() + min(60, budget.remaining_seconds())
    try:
        actions.step("app.stop")
        actions.step("app.launch")
        result = reopen()
        record["status"] = "app_reopened"
        pub.save()
        return result
    except BaseException:
        record["status"] = "failed"
        pub.save()
        raise
    finally:
        actions.recovery_deadline = None
