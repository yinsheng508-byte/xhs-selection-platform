"""Transactional observation ingestion; no acquisition/collector behavior."""

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.goods_dedup import GoodsAdmission
from xhs_platform.catalog.store import ingest
from xhs_platform.contracts.batch import Batch
from xhs_platform.contracts.core import CoreError, canonical, digest
from xhs_platform.db.catalog_schema import collection_observations
from xhs_platform.db.receipt_schema import receipts
from xhs_platform.db.task_schema import agents, attempts, shards
from xhs_platform.tasks.service import attempt, fence, lock_shard, now, row


def captured_note_detail(obs):
    return obs.collector_type == "app_detail" and getattr(obs, "entity_type", None) == "note" and bool(getattr(obs, "fields", {}).get("note_detail"))


def origin_matches(obs, a, shard_id, recovery=False):
    origin = obs.origin
    if (
        origin is None
        or origin.attempt_id != a["id"]
        or origin.agent_id != a["agent_id"]
        or origin.device_id != a["device_id"]
        or a["shard_id"] != shard_id
    ):
        raise CoreError("ATTRIBUTION_MISMATCH")
    if obs.observed_at < a["started_at"]:
        raise CoreError("ATTRIBUTION_MISMATCH")
    until = a["finished_at"]
    valid = a["execution_context_history"].get("valid_until")
    if valid:
        until = (
            min(until, datetime.fromisoformat(valid)) if until else datetime.fromisoformat(valid)
        )
    if until and obs.observed_at > until:
        raise CoreError("ATTRIBUTION_MISMATCH")
    if obs.collector_type == "app_capture" or captured_note_detail(obs):
        if not origin.capture_session_id or not origin.request_page_key or origin.generation <= 0:
            raise CoreError("ATTRIBUTION_MISMATCH")
        bindings = a["execution_context_history"].get("bindings", [])
        if not any(
            b["context"].get("capture_session_id") == origin.capture_session_id
            and b["context"].get("generation") == origin.generation
            and datetime.fromisoformat(b["started_at"]) <= obs.observed_at
            and (not b.get("ended_at") or obs.observed_at <= datetime.fromisoformat(b["ended_at"]))
            for b in bindings
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")


def result_observation(result):
    if result.origin is None or result.observed_at is None:
        raise CoreError("ATTRIBUTION_MISMATCH")
    return SimpleNamespace(
        origin=result.origin,
        observed_at=result.observed_at,
        collector_type="app_capture" if result.origin.capture_session_id else "app_detail",
    )


def current_context(obs, context):
    if (obs.collector_type == "app_capture" or captured_note_detail(obs)) and (
        obs.origin.capture_session_id != context.get("capture_session_id")
        or obs.origin.generation != context.get("generation")
    ):
        raise CoreError("ATTRIBUTION_MISMATCH")


def authorize_recovery(conn, batch):
    batch = Batch.model_validate(batch)
    task, shard = lock_shard(conn, batch.shard_id)
    fence(conn, task, shard, batch.agent_id, batch.lease_token, batch.attempt_id)
    if task["id"] != batch.task_id or not (batch.observations or batch.results):
        raise CoreError("ATTRIBUTION_MISMATCH")
    for obs in [*batch.observations, *[result_observation(r) for r in batch.results]]:
        if obs.origin is None:
            raise CoreError("ATTRIBUTION_MISMATCH")
        a = row(conn, attempts, obs.origin.attempt_id)
        if a["id"] == batch.attempt_id or a["end_reason"] not in (
            "lease_expired",
            "paused",
            "retry_wait",
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        origin_matches(obs, a, shard["id"], True)
    context = dict(shard["execution_context_json"])
    authorized = dict(context.get("recover_uploads", {}))
    if len(authorized) >= 100:
        raise CoreError("OUTBOX_BACKPRESSURE", "technical")
    authorized[batch.idempotency_key] = {
        "digest": batch.payload_digest(),
        "revision": shard["checkpoint_revision"],
        "attempt_id": str(batch.attempt_id),
    }
    context["recover_uploads"] = authorized
    conn.execute(
        update(shards).where(shards.c.id == shard["id"]).values(execution_context_json=context)
    )
    return {"status": "authorized", "idempotency_key": batch.idempotency_key}


def ingest_batch(conn, batch, inject=None):
    batch = Batch.model_validate(batch)
    payload_digest = batch.payload_digest()
    task, shard = lock_shard(conn, batch.shard_id)
    if task["id"] != batch.task_id:
        raise CoreError("ATTRIBUTION_MISMATCH")
    old = (
        conn.execute(select(receipts).where(receipts.c.batch_key == batch.idempotency_key))
        .mappings()
        .first()
    )
    if old:
        if (
            old["payload_digest"] != payload_digest
            or old["task_id"] != batch.task_id
            or old["shard_id"] != batch.shard_id
        ):
            raise CoreError("IDEMPOTENCY_CONFLICT")
        origin = row(conn, attempts, batch.attempt_id)
        if (
            origin["agent_id"] != batch.agent_id
            or origin["shard_id"] != batch.shard_id
            or origin["lease_token_digest"] != digest(batch.lease_token)
        ):
            raise CoreError("STALE_LEASE")
        return old["response_json"]
    fence(conn, task, shard, batch.agent_id, batch.lease_token, batch.attempt_id)
    if shard["status"] != "running":
        raise CoreError("STATE_TRANSITION_INVALID")
    agent = row(conn, agents, batch.agent_id)
    if (
        batch.producer_name != agent["producer_name"]
        or batch.producer_version != agent["producer_version"]
    ):
        raise CoreError("ATTRIBUTION_MISMATCH")
    context = dict(shard["execution_context_json"])
    recovery = context.get("recover_uploads", {}).get(batch.idempotency_key)
    if recovery and (
        recovery["digest"] != payload_digest or recovery["attempt_id"] != str(batch.attempt_id)
    ):
        raise CoreError("IDEMPOTENCY_CONFLICT")
    revision = recovery["revision"] if recovery else batch.checkpoint_revision
    if revision != shard["checkpoint_revision"]:
        raise CoreError("CHECKPOINT_CONFLICT")
    state = dict(shard["checkpoint_json"])
    ledger = dict(state.get("results", {}))
    totals = {k: 0 for k in ("inserted", "reused", "new_entities", "new_hits", "skipped")}
    # All attribution is validated before inserting any facts.
    current = attempt(conn, shard)
    for obs in batch.observations:
        comment_page = obs.fields.get("note_comment_page")
        if comment_page:
            if task["task_type"] != "collect_note_comments" or context.get("note_id") != obs.entity_platform_id:
                raise CoreError("COMMENT_TARGET_MISMATCH", "validation")
        if obs.origin is None:
            raise CoreError("ATTRIBUTION_MISMATCH")
        if not recovery:
            current_context(obs, context)
        origin_matches(
            obs,
            row(conn, attempts, obs.origin.attempt_id) if recovery else current,
            shard["id"],
            bool(recovery),
        )
        if obs.source.keyword_id is not None and obs.source.keyword_id != shard["payload_json"].get(
            "keyword_id"
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        if (
            obs.source.sort_type
            and shard["payload_json"].get("sort_type")
            and obs.source.sort_type != shard["payload_json"]["sort_type"]
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        expected_keyword = shard["payload_json"].get("keyword_id")
        if expected_keyword is not None and (
            obs.source.keyword_id != expected_keyword
            or obs.source.source_ref != str(expected_keyword)
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        if task["task_type"] == "collect_shop_goods" and (
            obs.source.source_type != "shop_collection"
            or obs.source.source_ref != shard["payload_json"].get("seller_id")
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        if task["task_type"] == "collect_shop_goods":
            seller = shard["payload_json"]["seller_id"]
            if obs.entity_type == "shop" and obs.entity_platform_id != seller:
                raise CoreError("ATTRIBUTION_MISMATCH")
            if obs.entity_type == "goods" and obs.fields.get("seller_id") != seller:
                raise CoreError("ATTRIBUTION_MISMATCH")
    admission = GoodsAdmission(conn, task, shard, batch.observations)
    for obs in batch.observations:
        reason = admission.reason(obs, ledger)
        if reason:
            ledger["goods-dedup:" + obs.observation_key] = {
                "target_id": obs.entity_platform_id,
                "outcome": "skip",
                "reason": reason,
                "digest": digest(obs),
            }
            totals["skipped"] += 1
            continue
        result = ingest(
            conn, obs, batch.task_id, batch.shard_id, batch.producer_name, batch.producer_version
        )
        admission.admitted(obs, result)
        for key, value in result.items():
            totals[key] += value
        if result["skipped"]:
            key = "low-sales:" + obs.observation_key
            ledger[key] = {
                "target_id": obs.entity_platform_id,
                "outcome": "skip",
                "digest": digest(obs),
            }
        if inject:
            inject("observation")
    for result in batch.results:
        if result.origin is not None or recovery:
            obs = result_observation(result)
            origin_matches(
                obs,
                row(conn, attempts, obs.origin.attempt_id) if recovery else current,
                shard["id"],
                bool(recovery),
            )
            if not recovery:
                current_context(obs, context)
        value = result.model_dump(mode="json")
        key = result.result_key
        if key in ledger and ledger[key].get("digest") != digest(value):
            raise CoreError("IDEMPOTENCY_CONFLICT")
        ledger[key] = dict(value, digest=digest(value))
    if len(canonical(ledger).encode()) > 1024 * 1024:
        raise CoreError("OUTBOX_BACKPRESSURE", "technical")
    query = (
        select(collection_observations.c.entity_platform_id)
        .distinct()
        .where(collection_observations.c.shard_id == shard["id"])
    )
    if task["task_type"] in ("collect_goods", "collect_shop_goods"):
        query = query.where(collection_observations.c.qualified.is_(True))
    elif task["task_type"] == "collect_notes":
        query = query.where(collection_observations.c.entity_type == "note")
    observed_ids = set(conn.scalars(query))
    if task["task_type"] == "collect_note_comments":
        from xhs_platform.mobile.comments.persistence import confirmed as confirmed_comments
        observed_ids = set(confirmed_comments(conn, task["id"]))
    by_target = {}
    for value in ledger.values():
        target = value["target_id"]
        existing = by_target.get(target)
        if existing != "success":
            by_target[target] = value["outcome"]
    successful = set(
        by_target_id for by_target_id, outcome in by_target.items() if outcome == "success"
    )
    # Query-backed observations are authoritative; object-only success is for monitor/recalculation handlers.
    confirmed = observed_ids | (
        successful if not task["task_type"].startswith("collect_") else set()
    )
    success = len(confirmed)
    failures = sum(
        value in ("failed", "partial") and target not in confirmed
        for target, value in by_target.items()
    )
    skips = sum(v["outcome"] == "skip" for v in ledger.values())
    state["results"] = ledger
    state["confirmed_ids"] = sorted(confirmed)
    state["confirmed_counts"] = {"success": success, "failure": failures, "skip": skips}
    if not recovery:
        state["handler_state"] = batch.checkpoint.get(
            "handler_state", state.get("handler_state", {})
        )
    state["last_committed_batch_key"] = batch.idempotency_key
    if recovery:
        authorized = dict(context.get("recover_uploads", {}))
        authorized.pop(batch.idempotency_key)
        context["recover_uploads"] = authorized
    conn.execute(
        update(shards)
        .where(shards.c.id == shard["id"])
        .values(
            checkpoint_json=state,
            checkpoint_revision=revision + 1,
            execution_context_json=context,
            success_count=success,
            failure_count=failures,
            skip_count=skips,
            updated_at=now(conn),
        )
    )
    if inject:
        inject("checkpoint")
    response = {
        "receipt_id": str(uuid4()),
        "idempotency_key": batch.idempotency_key,
        "payload_digest": payload_digest,
        "status": "committed",
        "task_id": str(batch.task_id),
        "shard_id": str(batch.shard_id),
        "committed_at": now(conn).isoformat(),
        "inserted_observations": totals["inserted"],
        "reused_observations": totals["reused"],
        "new_entities": totals["new_entities"],
        "new_hits": totals["new_hits"],
        "confirmed_counts": {"success": success, "failure": failures, "skip": skips},
        "checkpoint_revision": revision + 1,
    }
    conn.execute(
        insert(receipts).values(
            receipt_id=response["receipt_id"],
            batch_key=batch.idempotency_key,
            task_id=batch.task_id,
            shard_id=batch.shard_id,
            payload_digest=payload_digest,
            contract_version=batch.contract_version,
            response_json=response,
        )
    )
    if inject:
        inject("receipt")
    return response
