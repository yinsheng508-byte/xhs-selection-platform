"""Reuse N01's search session and light projection, never its detail/complete lifecycle."""

import time
from dataclasses import asdict
from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.notes.collector import NotesCollector
from xhs_platform.mobile.notes.ingestion import NotePublisher
from xhs_platform.mobile.notes.navigation import NotesActions
from .ranking import rank


def discover(owner, pub, lease, budget):
    payload = lease.shard["payload_json"]
    path = "/comment-collections/" + str(lease.shard["task_id"]) + "/candidates"
    state = pub.state
    if payload.get("source_task_id"):
        value = owner.center.request("GET", path)
        state["discovery_incomplete"] = (
            len(value["items"]) < payload["candidate_target"] and not value["search_exhausted"]
        )
        state["targets"] = rank(value["items"], payload)
        return
    helper = NotesCollector(
        owner.center,
        owner.tools,
        owner.box,
        owner.device_id,
        owner.capture_factory,
        evidence_root=owner.evidence_root,
        evidence_prefix=owner.evidence_prefix,
    )
    actions = NotesActions(owner.tools, lease, budget)
    start = time.monotonic()
    last = start
    streak = 0
    last_page = 0
    state.setdefault("discovered", {})
    try:
        ctx, binding, segment_end = helper._open(pub, lease, actions, budget)
        owner.manager = helper.manager
        while len(state["discovered"]) < payload["candidate_target"]:
            lease.check()
            if budget.remaining_seconds() <= 0:
                raise CoreError("TIME_BUDGET", "business")
            if (
                time.monotonic() - start >= payload["discovery_seconds"]
                or time.monotonic() >= segment_end - 3
            ):
                break
            owner.manager.check()
            helper._check_capture_error()
            events = owner.manager.call("pull", {"context": asdict(ctx), "limit": 50})["events"]
            for event in events:
                # Reuse N01 event validation/projection while Core still counts only comments.
                from xhs_platform.mobile.goods.ingestion import Publisher

                Publisher.validate_event(pub, event, binding)
                if event["event_type"] != "notes_list_parsed":
                    continue
                before = len(state["discovered"])
                selected = []
                for row in event["payload"]["notes"]:
                    if row["note_id"] in state["discovered"]:
                        continue
                    if len(state["discovered"]) >= payload["candidate_target"]:
                        break
                    state["discovered"][row["note_id"]] = True
                    selected.append(row)
                ref = pub.evidence(event)
                observations = [NotePublisher.observation(pub, r, event, ref) for r in selected]
                pub.publish(
                    observations,
                    ack=lambda e=event: owner.manager.call(
                        "ack", {"context": asdict(ctx), "event_ids": [e["event_id"]]}
                    ),
                )
                page = int(event["context"]["page"])
                if event.get("stop_rule_eligible") is True and page > last_page:
                    streak = streak + 1 if len(state["discovered"]) == before else 0
                    last_page = page
                last = time.monotonic()
            owner.progress(owner.summary(pub))
            if len(state["discovered"]) >= payload["candidate_target"] or streak >= 3:
                break
            if time.monotonic() - last >= payload["no_request_seconds"]:
                break
            owner.manager.call("action_hint", {"origin": "fresh"})
            actions.swipe()
            lease.cancel.wait(0.5)
    finally:
        if helper.manager:
            owner.manager = helper.manager
            owner._close_capture(lease)
            helper.manager = None
    # Reconstruct from committed observations, including recovered original packets.
    value = owner.center.request("GET", path)
    state["discovered"] = {r["note_id"]: True for r in value["items"]}
    state["discovery_exhausted"] = streak >= 3
    state["discovery_incomplete"] = len(value["items"]) < payload["candidate_target"] and streak < 3
    state["targets"] = rank(value["items"], payload)
