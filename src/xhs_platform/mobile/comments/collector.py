"""One leased device traverses note roots/replies and settles only Core receipts."""

import time
from dataclasses import asdict
from urllib.parse import urljoin, urlsplit

import httpx

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.models import CaptureError
from xhs_platform.mobile.goods.budget import Budget
from xhs_platform.mobile.goods.navigation import Actions
from xhs_platform.mobile.goods.recovery import recover_pending
from xhs_platform.mobile.output import ProgressOutput

from .capture import CommentContext
from .ingestion import CommentPublisher
from .navigation import CommentActions
from .recovery import load_state
from .service import CommentRequest


def resolve_note(payload):
    if payload.get("note_id"):
        return payload["note_id"]
    url = payload.get("note_url", "")
    with httpx.Client(trust_env=False, timeout=8, follow_redirects=False) as client:
        for _ in range(5):
            p = urlsplit(url)
            if p.scheme not in ("http", "https") or p.hostname not in (
                "www.xiaohongshu.com",
                "xiaohongshu.com",
                "xhslink.com",
                "www.xhslink.com",
            ):
                raise CoreError("NOTE_LINK_INVALID", "validation")
            parts = p.path.strip("/").split("/")
            if (
                p.hostname.endswith("xiaohongshu.com")
                and len(parts) >= 2
                and parts[-2] in ("explore", "item")
            ):
                return parts[-1]
            # Resolve an ordinary public short link only; no platform API replay.
            with client.stream("GET", url) as response:
                location = response.headers.get("location")
                if response.status_code not in (301, 302, 303, 307, 308) or not location:
                    break
                url = urljoin(url, location)
    raise CoreError("NOTE_LINK_UNRESOLVED", "business")


class CommentCollector:
    def __init__(
        self,
        center,
        tools,
        box,
        device_id,
        capture_factory,
        *,
        evidence_root=None,
        evidence_prefix="comments",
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

    def task(self, pub):
        return self.center.request("GET", "/tasks/" + str(pub.lease.shard["task_id"]))

    def summary(self, pub, reason=None):
        task = self.task(pub)
        return {
            "task_id": str(pub.lease.shard["task_id"]),
            "mode": "comment_collection",
            "phase": pub.state.get("phase"),
            "stop_reason": reason or pub.state.get("stop_reason"),
            "coverage": task.get("comment_summary", {}),
            "budget": pub.state.get("budget", {}),
            **self.box.summary(),
        }

    def plan(self, pub, lease, budget):
        p = lease.shard["payload_json"]
        if not pub.state["targets"] and p.get("resume_from_task_id"):
            parent = self.center.request("GET", "/tasks/" + p["resume_from_task_id"])
            pub.state["targets"] = [
                r["selection_json"] for r in parent["comment_summary"]["targets"]
            ]
        if not pub.state["targets"]:
            if p["mode"] == "single":
                pub.state["targets"] = [{"note_id": resolve_note(p), "reason": "explicit_target"}]
            else:
                from .discovery import discover

                discover(self, pub, lease, budget)
        choices = pub.state["targets"]
        if not choices:
            raise CoreError("COMMENT_DISCOVERY_NO_SAMPLES", "business")
        value = self.center.request(
            "POST",
            "/shards/" + str(lease.shard["id"]) + "/comment-plan",
            lease.auth | {"expected_revision": pub.revision, "choices": choices},
        )
        pub.revision = value["checkpoint_revision"]
        pub.state["comment_plan"] = {
            "hash": value["plan_hash"],
            "target_count": value["target_count"],
        }
        pub.checkpoint()

    def _close_capture(self, lease):
        lease.on_renew = None
        if self.manager:
            manager, self.manager = self.manager, None
            manager.stop()

    def _open(self, pub, lease, note_id, actions, budget):
        ctx = CommentContext(
            lease.agent_id,
            self.device_id,
            str(lease.shard["task_id"]),
            str(lease.shard["id"]),
            str(lease.shard["attempt_id"]),
            note_id,
            lease_token=lease.shard["lease_token"],
        )
        seconds = min(600, int(budget.remaining_seconds()))
        if seconds < 10:
            raise CoreError("TIME_BUDGET", "business")
        self.manager = self.capture_factory(ctx, seconds)
        binding = self.manager.start(
            ctx,
            allow_proxy=True,
            lease_valid_until=lease.deadline,
            generation_base=pub.state["generation"],
        )
        pub.state.update(generation=binding["generation"], active_note_id=note_id, phase="comments")
        pub.checkpoint(
            {
                "device_id": self.device_id,
                "note_id": note_id,
                "capture_session_id": binding["capture_session_id"],
                "generation": binding["generation"],
                "collection_mode": "comments",
            }
        )
        manager = self.manager
        lease.on_renew = lambda until: manager.call("renew", {"lease_valid_until": until})
        actions.open_note(note_id)
        manager.call("confirm", {"capture_session_id": binding["capture_session_id"]})
        return ctx, binding, time.monotonic() + seconds

    def collect_note(self, pub, lease, note_id, actions, budget, limits):
        progress = pub.state["note_progress"].setdefault(note_id, {"elapsed": 0.0})
        started = time.monotonic()
        ctx, binding, segment_end = self._open(pub, lease, note_id, actions, budget)
        last_event = time.monotonic()
        reason = "no_new_request_budget"
        try:
            while True:
                lease.check()
                if budget.remaining_seconds() < 10:
                    # Keep time for original-packet settlement and owned cleanup;
                    # do not start a fresh App navigation as capture scope expires.
                    raise CoreError("TIME_BUDGET", "business")
                if limits.mode == "keyword" and progress["elapsed"] >= limits.per_note_seconds:
                    reason = "per_note_time_budget"
                    break
                if time.monotonic() >= segment_end - 3:
                    self._close_capture(lease)
                    ctx, binding, segment_end = self._open(pub, lease, note_id, actions, budget)
                self.manager.check()
                status = self.manager.call("status", {})
                if status.get("last_error"):
                    failure = status["last_error"]
                    code = failure["code"] if isinstance(failure, dict) else failure
                    category = (
                        failure.get("category", "technical")
                        if isinstance(failure, dict)
                        else "technical"
                    )
                    # The native page can independently identify login/security restrictions.
                    actions.step("app.current_page")
                    raise CaptureError(code.removeprefix("CAPTURE_"), category)
                events = self.manager.call("pull", {"context": asdict(ctx), "limit": 50})["events"]
                pages = {}
                for event in events:
                    pub.validate_event(event, binding)
                    pages.setdefault(event["request_page_key"], []).append(event)
                for group in pages.values():
                    expected = group[0]["payload"]["comment_page"]["chunk_count"]
                    if len(group) != expected:
                        raise CoreError("COMMENT_TRANSPORT_CHUNKS_MISSING", "technical")
                    observations = [
                        pub.observation(e["payload"]["comment_page"], e, pub.evidence(e))
                        for e in group
                    ]
                    pub.publish(
                        observations,
                        ack=lambda g=group, ctx=ctx: self.manager.call(
                            "ack", {"context": asdict(ctx), "event_ids": [e["event_id"] for e in g]}
                        ),
                    )
                    last_event = time.monotonic()
                    self.hook("uploaded", pub)
                report = self.summary(pub)
                target = next(r for r in report["coverage"]["targets"] if r["note_id"] == note_id)
                self.progress(report)
                progress["elapsed"] += max(0, time.monotonic() - started)
                started = time.monotonic()
                if target["status"] == "completed":
                    reason = "configured_depth_complete"
                    break
                if time.monotonic() - last_event >= limits.no_request_seconds:
                    break
                actions.advance(progress)
                lease.cancel.wait(0.5)
        finally:
            progress["elapsed"] += max(0, time.monotonic() - started)
            self._close_capture(lease)
            pub.save()
        self.center.request(
            "POST",
            "/shards/" + str(lease.shard["id"]) + "/comment-target-stop",
            lease.auth | {"note_id": note_id, "reason": reason},
        )
        return reason

    def execute(self, shard, lease):
        state = load_state(self.box, shard, self.device_id)
        limits = CommentRequest.model_validate(
            {k: v for k, v in shard["payload_json"].items() if k not in ("keyword_id", "sort_type")}
        )
        lease.action("start")
        pub = CommentPublisher(
            self.center,
            lease,
            self.box,
            self.device_id,
            state,
            self.evidence_root,
            self.evidence_prefix,
        )
        budget = Budget(state, limits, pub.save)
        actions = CommentActions(self.tools, lease, budget)
        error, cleanup, reason = None, True, "configured_depth_complete"
        try:
            recover_pending(pub)
            self.plan(pub, lease, budget)
            for target in state["targets"]:
                lease.check()
                if target.get("include", True) is False:
                    continue
                live = self.task(pub)["comment_summary"]
                if any(
                    r["note_id"] == target["note_id"] and r["status"] == "completed"
                    for r in live["targets"]
                ):
                    continue
                try:
                    reason = self.collect_note(
                        pub, lease, target["note_id"], actions, budget, limits
                    )
                except CaptureError as exc:
                    if limits.mode != "keyword" or exc.category != "business":
                        raise
                    self._close_capture(lease)
                    self.center.request(
                        "POST",
                        "/shards/" + str(lease.shard["id"]) + "/comment-target-stop",
                        lease.auth | {"note_id": target["note_id"], "reason": exc.code},
                    )
                    errors = state.setdefault("note_errors", {})
                    errors[exc.code] = errors.get(exc.code, 0) + 1
                    if errors[exc.code] >= 2:
                        raise
                    reason = exc.code
                pub.checkpoint()
        except CaptureError as exc:
            error = CoreError(exc.code, exc.category, retryable=exc.category == "technical")
            reason = exc.code
        except CoreError as exc:
            error = exc
            reason = lease.reason or exc.error.code
        except (OSError, httpx.HTTPError, ValueError) as exc:
            state["internal_error_type"] = type(exc).__name__
            error = CoreError("COMMENT_INTERNAL_ERROR", "technical")
            reason = "comment_internal_error"
        finally:
            try:
                self._close_capture(lease)
            except CaptureError:
                cleanup = False
            try:
                cleanup_actions = Actions(self.tools)
                cleanup_actions.step("app.open")
                cleanup = cleanup_actions.home() and cleanup
            except CoreError:
                cleanup = False
            budget.pause()
        state.update(
            phase="stopped", stop_reason=reason, last_error=error.json() if error else None
        )
        pub.save()
        blocked = not cleanup or bool(
            error
            and error.error.category in ("risk", "conflict")
            and reason not in ("user_paused", "user_cancelled", "shutdown")
        )
        try:
            live = lease.poll()
            if live["status"] == "running" and not lease.cancel.is_set():
                if error and state.get("active_note_id"):
                    self.center.request(
                        "POST",
                        "/shards/" + str(shard["id"]) + "/comment-target-stop",
                        lease.auth | {"note_id": state["active_note_id"], "reason": reason},
                    )
                pub.checkpoint()
                if not cleanup:
                    lease.action("fail", error=CoreError("CLEANUP_CONFLICT", "risk").json())
                elif error and error.error.code not in (
                    "TIME_BUDGET",
                    "OPERATION_BUDGET",
                    "SWIPE_BUDGET",
                ):
                    counts = state.setdefault("errors_by_code", {})
                    counts[error.error.code] = counts.get(error.error.code, 0) + 1
                    error.error.retryable = error.error.retryable and counts[error.error.code] < 2
                    pub.checkpoint()
                    lease.action("fail", error=error.json())
                elif self.box.pending(shard["id"]):
                    lease.action("fail", error=CoreError("OUTBOX_PENDING", "technical").json())
                else:
                    lease.action("complete")
            elif live["status"] == "running" and reason == "shutdown":
                lease.action(
                    "fail",
                    error=CoreError("PROCESS_INTERRUPTED", "technical", retryable=True).json(),
                )
        except CoreError:
            blocked = True
        report = self.summary(pub, reason) | {"cleanup_ok": cleanup, "device_blocked": blocked}
        self.progress(report)
        return report
