"""An explicit notes shard runs autonomously under the existing device/center lease."""

import copy
import time
from dataclasses import asdict

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.goods.budget import Budget
from xhs_platform.mobile.goods.navigation import Actions
from xhs_platform.mobile.goods.recovery import recover_pending, recovery_record, restart_app
from xhs_platform.mobile.output import ProgressOutput
from xhs_platform.mobile.progress import ProgressWatch

from .ingestion import NotePublisher
from .limits import NoteLimits
from .models import NoteContext
from .navigation import NotesActions
from .recovery import load_state

# A captured batch spans many tall note cards. Allow normal traversal before
# treating absence of another request as a bounded stop; overall budgets remain shared.
NO_REQUEST_WAIT_SECONDS = 180


class NotesCollector:
    def __init__(
        self,
        center,
        tools,
        box,
        device_id,
        capture_factory,
        *,
        evidence_root=None,
        evidence_prefix="notes",
        progress=None,
        hook=None,
    ):
        self.center, self.tools, self.box, self.device_id = center, tools, box, device_id
        self.capture_factory, self.evidence_root, self.evidence_prefix = (
            capture_factory,
            evidence_root,
            evidence_prefix,
        )
        self.progress = ProgressOutput(progress)
        self.hook = hook or (lambda phase, pub: None)
        self.manager = None

    def summary(self, state, shard, limits):
        pending_ids = set()
        import json

        for packet in self.box.pending(shard["id"]):
            pending_ids.update(
                o["entity_platform_id"]
                for o in json.loads(packet["payload_json"]).get("observations", [])
                if o["entity_type"] == "note"
            )
        counts = {
            k: sum(i.get("status") == k for i in state.get("detail_queue", []))
            for k in ("succeeded", "partial", "failed", "pending", "running", "unattempted")
        }
        used = state.get("budget", {})
        return {
            "task_id": str(shard["task_id"]),
            "shard_id": str(shard["id"]),
            "attempt_id": str(shard["attempt_id"]),
            "device_id": self.device_id,
            "output":self.progress.status(),
            "keyword": shard["payload_json"]["keyword"],
            "target": limits.target,
            "phase": state.get("phase"),
            "stop_reason": state.get("stop_reason"),
            "list_confirmed_unique": state.get(
                "list_confirmed_unique", len(state.get("confirmed_ids", []))
            ),
            "list_local_pending": len(pending_ids - set(state.get("confirmed_ids", []))),
            "detail_selected": len(state.get("detail_queue", [])),
            "details": counts,
            "duplicate_count": state.get("duplicates", 0),
            "rejected_rows": state.get("rejected_rows", 0),
            "missing_fields": {
                field: sum(
                    row["fields"].get(field) is None for row in state.get("rows", {}).values()
                )
                for field in (
                    "title",
                    "published_at",
                    "likes_count",
                    "collects_count",
                    "comments_count",
                )
            },
            "streak": state.get("streak", 0),
            "eligible_pages": state.get("eligible_pages", 0),
            "remaining_seconds": max(0, limits.max_runtime_seconds - used.get("elapsed", 0)),
            "remaining_operations": max(0, limits.max_operations - used.get("operations", 0)),
            "remaining_swipes": max(0, limits.max_swipes - used.get("swipes", 0)),
            "last_error": state.get("last_error"),
            "new_entities": state.get("ingest_totals", {}).get("new_entities", 0),
            "recovery":copy.deepcopy(state.get("recovery")),
            **self.box.summary(),
        }

    def _open(self, pub, lease, actions, budget):
        p = lease.shard["payload_json"]
        context = NoteContext(
            lease.agent_id,
            self.device_id,
            str(lease.shard["task_id"]),
            str(lease.shard["id"]),
            str(lease.shard["attempt_id"]),
            str(p["keyword_id"]),
            p["keyword"],
            lease_token=lease.shard["lease_token"],
        )
        seconds = min(600, int(budget.remaining_seconds()))
        if seconds < 1:
            raise CoreError("TIME_BUDGET", "business")
        started = time.monotonic()
        self.manager = self.capture_factory(context, seconds)
        binding = self.manager.start(
            context,
            allow_proxy=True,
            lease_valid_until=lease.deadline,
            generation_base=pub.state.get("generation", 0),
        )
        pub.state.update(generation=binding["generation"], phase="searching")
        pub.checkpoint(
            {
                "device_id": self.device_id,
                "capture_session_id": binding["capture_session_id"],
                "generation": binding["generation"],
                "keyword_id": p["keyword_id"],
                "sort_type": "general",
            }
        )
        manager = self.manager
        lease.on_renew = lambda until: manager.call("renew", {"lease_valid_until": until})
        self.manager.call("action_hint", {"origin": "fresh"})
        actions.search(p["keyword"])
        self.manager.call("confirm", {"capture_session_id": binding["capture_session_id"]})
        scope = min(started + seconds, getattr(self.manager, "scope_deadline", float("inf")))
        from xhs_platform.mobile.goods.activation import activate
        binding = activate(self.manager, context, binding, pub, lease, budget, scope, actions.refresh,
                           recovery_deadline=getattr(actions, "recovery_deadline", None))
        pub.state["phase"] = "list"
        pub.save()
        return context, binding, scope

    def _process(self, event, pub, binding, context, target, restoring_until=0):
        pub.validate_event(event, binding)
        if event.get("event_type") != "notes_list_parsed":
            raise CoreError("NOTE_EVENT_TYPE_MISMATCH", "validation")
        rows = event["payload"]["notes"]
        page = int(event["context"]["page"])
        key = digest([event["context"]["keyword_id"], page, sorted(r["note_id"] for r in rows)])

        def ack():
            return self.manager.call(
                "ack", {"context": asdict(context), "event_ids": [event["event_id"]]}
            )

        if key in pub.state["processed_pages"]:
            ack()
            return
        before = set(pub.confirmed)
        selected = []
        identities = set(before)
        for row in rows:
            if row["note_id"] in identities:
                pub.state["duplicates"] += 1
                continue
            if len(identities) >= target:
                break
            identities.add(row["note_id"])
            selected.append(row)
            pub.state["rows"][row["note_id"]] = copy.deepcopy(row)
        evidence = pub.evidence(event)
        pub.publish([pub.observation(row, event, evidence) for row in selected], ack=ack)
        if selected and pub.state.get("recovery",{}).get("status") in {"app_reopened","capture_reopened"}:
            pub.state["recovery"]["status"] = "business_resumed"
        new = len(set(pub.confirmed) - before)
        eligible = event.get("stop_rule_eligible") is True and page > restoring_until
        previous_page = pub.state.get("eligible_last_page", 0)
        eligible = eligible and page > previous_page
        seen_gap = {
            record["page"]
            for record in pub.state["processed_pages"].values()
            if previous_page < record["page"] < page
        }
        if eligible and previous_page and len(seen_gap) != page - previous_page - 1:
            pub.state["streak"] = 0
        pub.state["processed_pages"][key] = {"page": page, "new": new, "eligible": eligible}
        if eligible:
            pub.state["streak"] = 0 if new else pub.state["streak"] + 1
            pub.state["eligible_pages"] += 1
            pub.state["eligible_last_page"] = page
        pub.state["rejected_rows"] = pub.state.get("rejected_rows", 0) + event["payload"].get(
            "rejected_rows", 0
        )
        pub.state["last_page_number"] = max(pub.state.get("last_page_number", 0), page)
        pub.checkpoint()
        self.hook("uploaded", pub)

    def _collect_details(self, pub, actions, context, binding, limits, budget, segment_end):
        from .detail import collect_detail
        from .ranking import ensure_queue

        queue = ensure_queue(pub.state, pub.lease.shard["payload_json"], pub.confirmed)
        pub.state["details_incomplete"] = any(i["status"] != "succeeded" for i in queue)
        pub.checkpoint()
        if not pub.state["details_incomplete"]:
            pub.state["details_incomplete"] = False
            return
        self.progress(self.summary(pub.state, pub.lease.shard, limits))
        # Re-search is a new generation; old list callbacks cannot enter its detail cache.
        pub.lease.on_renew = None
        self.manager.stop()
        self.manager = None
        pub.state["repositioned"] = True
        context, binding, segment_end = self._open(pub, pub.lease, actions, budget)
        pub.state["phase"] = "details"
        last_page = time.monotonic()
        while any(i["status"] in {"pending", "running"} for i in queue):
            pub.lease.check()
            if budget.remaining_seconds() <= 0:
                raise CoreError("TIME_BUDGET", "business")
            if time.monotonic() >= segment_end - 3:
                break
            self.manager.check()
            self._check_capture_error()
            events = self.manager.call("pull", {"context": asdict(context), "limit": 50})["events"]
            for event in events:
                if event["event_type"] != "notes_list_parsed":
                    continue
                pub.validate_event(event, binding)
                selected = {i["note_id"] for i in queue}
                rows = [r for r in event["payload"]["notes"] if r["note_id"] in selected]
                for row in rows:
                    pub.state["rows"][row["note_id"]] = copy.deepcopy(row)
                ref = pub.evidence(event)
                pub.publish(
                    [pub.observation(r, event, ref) for r in rows],
                    ack=lambda e=event: self.manager.call(
                        "ack", {"context": asdict(context), "event_ids": [e["event_id"]]}
                    ),
                )
                last_page = time.monotonic()
            for item in queue:
                if item["status"] not in {"pending", "running"}:
                    continue
                try:
                    collect_detail(item, pub, actions, self.manager, context, binding)
                except CaptureError as exc:
                    if exc.category == "conflict":
                        raise
                    item.update(status="failed", code=exc.code)
                except CoreError as exc:
                    if exc.error.category != "business":
                        raise
                    item.update(status="failed", code=exc.error.code)
                pub.save()
                self.progress(self.summary(pub.state, pub.lease.shard, limits))
            if not any(i["status"] in {"pending", "running"} for i in queue):
                break
            if time.monotonic() - last_page > NO_REQUEST_WAIT_SECONDS:
                break
            self.manager.call("action_hint", {"origin": "fresh"})
            actions.swipe()
            pub.lease.cancel.wait(0.5)
            self.progress(self.summary(pub.state, pub.lease.shard, limits))
        for item in queue:
            if item["status"] == "pending":
                item.update(status="unattempted", code="DETAIL_NOT_VISIBLE_WITHIN_BUDGET")
        pub.state["details_incomplete"] = any(i["status"] != "succeeded" for i in queue)
        pub.checkpoint()

    def _check_capture_error(self):
        error = self.manager.call("status", {}).get("last_error")
        if error:
            code = error.get("code", "NOTE_CAPTURE_FAILED") if isinstance(error, dict) else error
            category = (
                error.get("category", "technical") if isinstance(error, dict) else "technical"
            )
            raise CaptureError(code.removeprefix("CAPTURE_"), category)

    def _recover(self, pub, lease, actions, budget, failure):
        code = failure.code if isinstance(failure, CaptureError) else failure.error.code
        category = failure.category if isinstance(failure, CaptureError) else failure.error.category
        last = getattr(self.tools.session, "last_failure", None) or {}
        pure_read = (category == "technical" and not code.startswith("CAPTURE_")
                     and last.get("op") in {"observe", "probe"} and not last.get("dispatched"))
        if code in {"APP_STALL_SUSPECTED", "APP_STALL_CONFIRMED"} or pure_read:
            return restart_app(pub, actions, budget, self.manager,
                               lambda:self._open(pub, lease, actions, budget), code)
        record = recovery_record(pub.state)
        if code not in {"CAPTURE_SIDECAR_UNAVAILABLE", "CAPTURE_CONTROL_UNAVAILABLE",
                        "CAPTURE_RENEW_FAILED", "CAPTURE_PROCESSING_TIMEOUT",
                        "CAPTURE_PROCESSING_BACKPRESSURE", "CAPTURE_NO_PROGRESS",
                        "CAPTURE_ACTIVATION_TIMEOUT"} or record["capture_count"] >= 1:
            raise failure
        lease.on_renew = None
        lease.check()
        record.update(capture_count=record["capture_count"]+1, status="pending", reason=code)
        pub.save()
        recover_pending(pub)
        if self.manager:
            self.manager.stop()
        pub.state["repositioned"] = True
        result = self._open(pub, lease, actions, budget)
        record["status"] = "capture_reopened"
        pub.save()
        return result

    def execute(self, shard, lease):
        state = load_state(self.box, shard, self.device_id)
        limits = NoteLimits.model_validate(shard["payload_json"])
        lease.action("start")
        pub = NotePublisher(
            self.center,
            lease,
            self.box,
            self.device_id,
            state,
            self.evidence_root,
            self.evidence_prefix,
        )
        budget = Budget(state, limits, pub.save)
        actions = NotesActions(self.tools, lease, budget)
        error, cleanup, reason = None, True, None
        resources_ok = True
        restoring_until = state.get("last_page_number", 0)
        try:
            recover_pending(pub)
            state.pop("qualified_confirmed", None)
            state["list_confirmed_unique"] = len(pub.confirmed)
            opened = None
            while True:
                try:
                    if opened is None:
                        opened = self._open(pub, lease, actions, budget)
                    context, binding, segment_end = opened
                    last_page_at = time.monotonic()
                    watch = ProgressWatch()
                    while len(pub.confirmed) < limits.target and (state.get("repositioned") or state["streak"] < 3):
                        lease.check()
                        if budget.remaining_seconds() <= 0:
                            raise CoreError("TIME_BUDGET", "business")
                        if time.monotonic() >= segment_end - 3:
                            lease.on_renew = None
                            self.manager.stop()
                            self.manager = None
                            context, binding, segment_end = self._open(pub, lease, actions, budget)
                        self.manager.check()
                        self._check_capture_error()
                        events = self.manager.call("pull", {"context": asdict(context), "limit": 50})[
                            "events"
                        ]
                        for event in sorted(events, key=lambda e: int(e["context"].get("page") or 0)):
                            self._process(event, pub, binding, context, limits.target, restoring_until)
                            last_page_at = time.monotonic()
                            watch.page()
                        self.progress(self.summary(state, shard, limits))
                        if len(pub.confirmed) >= limits.target or (state["streak"] >= 3 and not state.get("repositioned")):
                            break
                        if time.monotonic() - last_page_at > NO_REQUEST_WAIT_SECONDS:
                            reason = "no_new_request_budget"
                            break
                        self.manager.call("action_hint", {"origin": "fresh"})
                        if watch.due():
                            code = watch.classify(actions.step("ui.dump"), pending=bool(self.box.pending(shard["id"])))
                            raise CoreError(code, "business" if code == "UI_END_REACHED" else "technical")
                        watch.swiped(actions.swipe())
                        lease.cancel.wait(0.5)
                    reason = reason or (
                        "target_reached" if len(pub.confirmed) >= limits.target else "no_new_note_pages"
                    )
                    state["phase"] = "details"
                    pub.checkpoint()
                    self._collect_details(pub, actions, context, binding, limits, budget, segment_end)
                    break
                except (CoreError, CaptureError) as failure:
                    opened = self._recover(pub, lease, actions, budget, failure)
        except CaptureError as exc:
            error = CoreError(exc.code, exc.category, retryable=exc.category == "technical")
            reason = exc.code.lower()
        except CoreError as exc:
            error, reason = exc, (lease.reason or exc.error.code.lower())
            if exc.error.code in {"TIME_BUDGET", "OPERATION_BUDGET", "SWIPE_BUDGET"}:
                from .ranking import ensure_queue

                queue = ensure_queue(state, shard["payload_json"], pub.confirmed)
                for item in queue:
                    if item["status"] in {"pending", "running"}:
                        item.update(status="unattempted", code=exc.error.code)
                state["details_incomplete"] = any(item["status"] != "succeeded" for item in queue)
        except Exception as exc:  # noqa: BLE001 -- sanitized Collector boundary
            state["internal_error_type"] = type(exc).__name__
            error, reason = CoreError("NOTES_INTERNAL_ERROR", "technical"), "notes_internal_error"
        finally:
            lease.on_renew = None
            if self.manager:
                try:
                    self.manager.stop()
                except CaptureError as exc:
                    resources_ok = cleanup = False
                    state["resource_cleanup_error"] = exc.public()
                else:
                    self.manager = None
            try:
                cleanup = Actions(self.tools).home() and cleanup
            except CoreError as exc:
                state["cleanup_error"] = exc.json()
                cleanup = False
            resources_ok = resources_ok and not self.tools.session.quarantined
            budget.pause()
        state.update(
            stop_reason=reason, phase="stopped", last_error=error.json() if error else None
        )
        pub.save()
        state["cleanup"] = {"resources_ok":resources_ok,"ui_home_ok":cleanup,
                            "resource_error":state.get("resource_cleanup_error"),
                            "ui_error":state.get("cleanup_error")}
        blocked = not resources_ok or bool(error and error.error.category in {"risk", "conflict"})
        try:
            live = lease.poll()
            if live["status"] == "running" and not lease.cancel.is_set():
                pub.checkpoint()
                if not resources_ok:
                    lease.action("fail", error=CoreError("CLEANUP_CONFLICT", "risk").json())
                elif error and error.error.code not in {
                    "TIME_BUDGET",
                    "OPERATION_BUDGET",
                    "SWIPE_BUDGET",
                    "NO_NEW_REQUEST_BUDGET",
                }:
                    failures = state.setdefault("errors_by_code", {})
                    failures[error.error.code] = failures.get(error.error.code, 0) + 1
                    error.error.retryable = error.error.retryable and failures[error.error.code] < 2
                    pub.checkpoint()
                    lease.action("fail", error=error.json())
                elif self.box.pending(shard["id"]):
                    blocked = True
                    lease.action("fail", error=CoreError("OUTBOX_PENDING", "technical").json())
                elif state.get("details_incomplete"):
                    state["stop_reason"] = "note_detail_incomplete"
                    state["last_error"] = CoreError("NOTE_DETAIL_INCOMPLETE", "business").json()
                    pub.checkpoint()
                    lease.action(
                        "fail", error=CoreError("NOTE_DETAIL_INCOMPLETE", "business").json()
                    )
                else:
                    lease.action("complete")
            elif live["status"] == "running" and reason == "shutdown":
                lease.action(
                    "fail",
                    error=CoreError("PROCESS_INTERRUPTED", "technical", retryable=True).json(),
                )
        except CoreError:
            blocked = True
        report = self.summary(state, shard, limits) | {
            "device_blocked": blocked,
            "cleanup_ok": cleanup,
            "resource_cleanup_ok":resources_ok,
            "cleanup":state["cleanup"],
        }
        self.progress(report)
        return report
