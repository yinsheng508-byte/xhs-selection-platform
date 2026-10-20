"""Keep device cleanup separate from center lease reclamation."""

from xhs_platform.mobile.goods.recovery import load_state as goods_state
from xhs_platform.mobile.notes.recovery import load_state as notes_state


def disposition(report):
    error = report.get("last_error") or {}
    if error.get("category") == "risk":
        return "paused"
    if not report.get("resource_cleanup_ok", report.get("cleanup_ok", False)):
        return "unhealthy"
    if report.get("stop_reason") in ("lease_lost", "capture_renew_failed"):
        return "recovering"
    return "unhealthy" if report.get("device_blocked") else "idle"


def business_checkpoint(view, shard, device_id):
    """Existing loaders preserve budgets, page ledgers and explicit retry epochs.

    The view selects the last saved state for this shard across local slots.
    Collectors always open a fresh capture/search and observe new UI anchors;
    none of the old device's coordinate/SDK bindings is transferred.
    """
    loader = notes_state if shard["shard_type"] == "collect_notes" else goods_state
    return loader(view, shard, device_id)
