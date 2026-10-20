"""Original packets and selected-note progress survive restarts and explicit retries."""

import copy

from xhs_platform.contracts.core import CoreError


def load_state(box, shard, device_id):
    state = copy.deepcopy(shard["checkpoint_json"].get("handler_state", {}))
    saved = box.checkpoint(shard["id"], device_id)
    if saved:
        if str(saved["task_id"]) != str(shard["task_id"]):
            raise CoreError("ATTRIBUTION_MISMATCH")
        state = copy.deepcopy(saved["checkpoint_json"].get("handler_state", {}) or state)
    authorization = shard["checkpoint_json"].get("handler_state", {}).get("retry_authorization", {})
    if authorization.get("epoch", 0) > state.get("handled_retry_epoch", 0):
        state.pop("budget", None)
        state["errors_by_code"] = {}
        state["handled_retry_epoch"] = authorization["epoch"]
        for item in state.get("detail_queue", []):
            if item.get("status") in {"failed", "partial", "unattempted"}:
                if item["status"] == "partial":
                    item.pop("inflight_key", None)
                item["status"] = "pending"
    state.setdefault("schema_version", "notes-checkpoint-1")
    state.setdefault("rows", {})
    state.setdefault("processed_pages", {})
    state.setdefault("streak", 0)
    state.setdefault("duplicates", 0)
    state.setdefault("eligible_pages", 0)
    state.setdefault("generation", 0)
    if state["generation"] or state["processed_pages"]:
        state["repositioned"] = True
    return state
