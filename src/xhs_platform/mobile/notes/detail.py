"""Normal note opening, request-bound detail proof and durable center readback."""

import time
from dataclasses import asdict
from urllib.parse import quote

from xhs_platform.contracts.core import CoreError, digest


def collect_detail(item, pub, actions, manager, context, binding):
    identity = item["note_id"]
    if item.get("inflight_key"):
        value = pub.center.request(
            "GET",
            "/catalog/notes/" + quote(identity, safe="") + "?detail_key=" + item["inflight_key"],
        )
        if value.get("detail_observation_key") == item["inflight_key"]:
            details = value["detail"]
            item["status"] = (
                "partial" if details["body_completeness"] == "oversized" else "succeeded"
            )
            item["body_completeness"] = details["body_completeness"]
            item["source_kind"] = details["source_kind"]
            pub.checkpoint()
            return True
    row = pub.state["rows"][identity]
    target = actions.visible_target(row, list(pub.state["rows"].values()))
    if target is None:
        return False
    manager.call("select_detail", {"note_id": identity})
    item["status"] = "running"
    pub.checkpoint()
    entered = False
    try:
        actions.step("app.tap", selector={"text": target})
        entered = True
        actions.step("app.wait_for", condition={"page_type": "note_detail"})
        manager.call("confirm_detail", {"note_id": identity})
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            pub.lease.check()
            result = manager.call("confirm_detail", {"note_id": identity})
            if result.get("error"):
                raise CoreError(result["error"], "business")
            events = manager.call("pull", {"context": asdict(context), "limit": 50})["events"]
            for event in events:
                if event["event_type"] != "note_detail_parsed":
                    # Concurrent list prefetch remains light and cannot count as a detail.
                    manager.call(
                        "ack", {"context": asdict(context), "event_ids": [event["event_id"]]}
                    )
                    continue
                pub.validate_event(event, binding)
                rows = event["payload"]["notes"]
                if len(rows) != 1 or rows[0]["note_id"] != identity:
                    raise CoreError("NOTE_DETAIL_IDENTITY_MISMATCH", "conflict")
                ref = pub.evidence(event)
                obs = pub.observation(rows[0], event, ref)
                obs.update(
                    observation_key=digest([event["event_id"], identity, "detail"]),
                    collector_type="app_detail",
                    parser_version="notes-detail-cache-widgets-1",
                )
                item["inflight_key"] = obs["observation_key"]
                pub.save()
                pub.publish(
                    [obs],
                    ack=lambda: manager.call(
                        "ack", {"context": asdict(context), "event_ids": [event["event_id"]]}
                    ),
                )
                item["status"] = (
                    "partial"
                    if rows[0]["fields"]["note_detail"]["body_completeness"] == "oversized"
                    else "succeeded"
                )
                item["source_kind"] = rows[0]["fields"]["note_detail"]["source_kind"]
                item["body_completeness"] = rows[0]["fields"]["note_detail"]["body_completeness"]
                pub.checkpoint()
                return True
            pub.lease.cancel.wait(0.2)
        item["transport_diagnostics"] = manager.call("diagnostics", {}).get("events", [])[-20:]
        raise CoreError("NOTE_DETAIL_RESPONSE_TIMEOUT", "technical", retryable=True)
    finally:
        if entered:
            actions.step("app.back")
            actions.step("app.wait_for", condition={"page_type": "search_notes_results"})
