"""Same task keeps its budget across pause, restart, and explicit retry."""

import copy
from xhs_platform.contracts.core import CoreError


def load_state(box, shard, device_id):
    state = copy.deepcopy(shard["checkpoint_json"].get("handler_state", {}))
    saved = box.checkpoint(shard["id"], device_id)
    if saved:
        if str(saved["task_id"]) != str(shard["task_id"]):
            raise CoreError("ATTRIBUTION_MISMATCH")
        local = copy.deepcopy(saved["checkpoint_json"].get("handler_state", {}))
        remote_budget = copy.deepcopy(state.get("budget", {}))
        if saved["center_confirmed_revision"] >= shard["checkpoint_revision"]:
            state = copy.deepcopy(saved["checkpoint_json"].get("handler_state", {}) or state)
        if local.get("budget"):
            local_budget = local["budget"]
            merged = dict(remote_budget)
            for field in ("elapsed", "operations", "swipes"):
                merged[field] = max(remote_budget.get(field, 0), local_budget.get(field, 0))
            if saved.get("updated_at", 0) >= (remote_budget.get("active_wall") or 0):
                merged["active_wall"] = local_budget.get("active_wall")
            state["budget"] = merged
    authorization = shard["checkpoint_json"].get("handler_state", {}).get("retry_authorization", {})
    if authorization.get("epoch", 0) > state.get("handled_retry_epoch", 0):
        state["handled_retry_epoch"] = authorization["epoch"]
        state["retry_authorization"] = authorization
    state.setdefault("generation", 0)
    state.setdefault("targets", [])
    state.setdefault("note_progress", {})
    state.setdefault("discovered", {})
    return state
