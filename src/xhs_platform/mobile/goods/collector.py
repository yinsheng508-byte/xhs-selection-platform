"""Bounded autonomous goods loop. All device actions use G01, facts use C1/C2."""

import copy
import json
import time
from dataclasses import asdict
from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.mobile.capture.failure import status_error
from xhs_platform.mobile.capture.models import CaptureError, Context
from xhs_platform.mobile.goods.budget import Budget, Limits
from xhs_platform.mobile.goods.detail import Detail, texts
from xhs_platform.mobile.goods.ingestion import Publisher
from xhs_platform.mobile.goods.navigation import Actions
from xhs_platform.mobile.goods.recovery import (
    load_state,
    recover_pending,
    recovery_record,
    restart_app,
)
from xhs_platform.mobile.goods.rules import PageBook, qualification
from xhs_platform.mobile.output import ProgressOutput
from xhs_platform.mobile.progress import ProgressWatch


class GoodsCollector:
    publisher_class = Publisher
    actions_class = Actions
    book_class = PageBook
    detail_class = Detail
    result_page = "search_goods_results"

    def __init__(
        self,
        center,
        tools,
        box,
        device_id,
        capture_factory,
        *,
        evidence_root=None,
        evidence_prefix="goods",
        progress=None,
        hook=None,
        seller_probe_factory=None,
    ):
        self.center, self.tools, self.box, self.device_id = center, tools, box, device_id
        self.capture_factory = capture_factory
        self.evidence_root = evidence_root
        self.evidence_prefix = evidence_prefix
        self.progress = ProgressOutput(progress)
        self.hook = hook or (lambda phase, pub: None)
        self.seller_probe_factory = seller_probe_factory
        self.manager = None

    def summary(self, state, shard=None):
        confirmed = set(state.get("confirmed_ids", []))
        pending_ids = set()
        if shard:
            confirmed = set(
                state.get("confirmed_ids", shard["checkpoint_json"].get("confirmed_ids", []))
            )
            for packet in self.box.pending(shard["id"]):
                for item in json.loads(packet["payload_json"]).get("observations", []):
                    sales = item.get("fields", {}).get("sales")
                    if sales is not None and int(sales) >= 10:
                        pending_ids.add(item["entity_platform_id"])
        limits = Limits.model_validate(shard["payload_json"]) if shard else Limits()
        used = state.get("budget", {})
        value = {
            k: copy.deepcopy(state.get(k))
            for k in (
                "phase",
                "stop_reason",
                "qualified_confirmed",
                "streak",
                "eligible_pages",
                "duplicates",
                "budget",
                "generation",
                "last_page_number",
                "last_committed_at",
                "last_committed_batch_key",
                "last_receipt_id",
                "recovery",
                "progress",
            )
        }
        value.update(
            device_id=self.device_id,
            output=self.progress.status(),
            pending_sales=len(state.get("pending_sales_ids", [])),
            low_sales_skip=len(state.get("low_sales_ids", [])),
            detail_success=sum(
                r["status"] == "success" for r in state.get("detail_results", {}).values()
            ),
            detail_failed=sum(
                r["status"] == "failed" for r in state.get("detail_results", {}).values()
            ),
            detail_remaining=len(state.get("details", {})),
            qualified_local_pending=len(pending_ids - confirmed),
            new_entities=state.get("ingest_totals", {}).get("new_entities", 0),
            new_hits=state.get("ingest_totals", {}).get("new_hits", 0),
            remaining_seconds=max(0, limits.max_runtime_seconds - used.get("elapsed", 0)),
            remaining_operations=max(0, limits.max_operations - used.get("operations", 0)),
            remaining_swipes=max(0, limits.max_swipes - used.get("swipes", 0)),
            last_error=state.get("internal_error") or state.get("last_error"),
            **(
                {
                    "detail_policy": state["detail_policy"],
                    "stage": state.get("stage"),
                    "list_done": state.get("list_done", False),
                    "list_stop_reason": state.get("list_stop_reason"),
                    "seller_missing": sum(
                        v.get("status") != "succeeded"
                        for gid, v in state.get("seller_queue", {}).items()
                        if gid in confirmed
                    ),
                    "seller_completed": sum(
                        v.get("status") == "succeeded"
                        for gid, v in state.get("seller_queue", {}).items()
                        if gid in confirmed
                    ),
                    "seller_conflict": sum(
                        v.get("status") == "conflict"
                        for gid, v in state.get("seller_queue", {}).items()
                        if gid in confirmed
                    ),
                    "seller_unverified": sum(
                        v.get("status") == "unverified"
                        for gid, v in state.get("seller_queue", {}).items()
                        if gid in confirmed
                    ),
                    "enrichment_not_requested": state.get("enrichment_not_requested", False),
                }
                if state.get("detail_policy")
                else {}
            ),
            **self.box.summary(),
        )
        if shard:
            value.update(
                task_id=str(shard["task_id"]),
                shard_id=str(shard["id"]),
                keyword=shard["payload_json"].get("keyword"),
                seller_id=shard["payload_json"].get("seller_id"),
                target=shard["payload_json"]["target"],
                attempt_id=str(shard["attempt_id"]),
                sort_type=shard["payload_json"].get("sort_type", "general"),
            )
        return value

    def _open_capture(self, pub, lease, actions, budget):
        payload = lease.shard["payload_json"]
        context = Context(
            lease.agent_id,
            self.device_id,
            str(lease.shard["task_id"]),
            str(lease.shard["id"]),
            str(lease.shard["attempt_id"]),
            str(payload["keyword_id"]),
            payload["keyword"],
            payload.get("sort_type", "general"),
            lease_token=lease.shard["lease_token"],
        )
        seconds = min(600, int(budget.remaining_seconds()))
        if seconds < 1:
            raise CoreError("TIME_BUDGET", "business")
        segment_started = time.monotonic()
        self.manager = self.capture_factory(context, seconds)
        base = max(
            pub.state.get("generation", 0),
            lease.shard["execution_context_json"].get("generation", 0),
        )
        binding = self.manager.start(
            context, allow_proxy=True, lease_valid_until=lease.deadline, generation_base=base
        )
        pub.state["generation"] = binding["generation"]
        pub.state["phase"] = "searching"
        pub.checkpoint(
            {
                "device_id": self.device_id,
                "capture_session_id": binding["capture_session_id"],
                "generation": binding["generation"],
                "keyword_id": payload["keyword_id"],
                "sort_type": payload.get("sort_type", "general"),
            }
        )
        manager = self.manager
        lease.on_renew = lambda until: manager.call("renew", {"lease_valid_until": until})
        manager.call("action_hint", {"origin": "fresh"})
        if payload.get("collect_suggestions") and not pub.state.get("suggestions_committed"):
            from xhs_platform.mobile.suggestions.reader import collect, enqueue_body

            if not pub.state.get("suggestions_pack"):
                words, observed = collect(actions, payload["keyword"])
                # Persist a bounded UI projection independently of optional screenshots.
                if self.evidence_root is not None:
                    import hashlib
                    from datetime import UTC, datetime, timedelta

                    from xhs_platform.mobile.capture.proxy import atomic_json, private_directory

                    at = datetime.now(UTC)
                    path = self.evidence_root / "suggestions" / (str(lease.shard["id"]) + ".json")
                    private_directory(path.parent)
                    atomic_json(
                        path,
                        {
                            "seed": payload["keyword"],
                            "words": words,
                            "xml": observed["xml"],
                            "device_id": self.device_id,
                            "observed_at": observed["captured_at"],
                            "observation_id": observed["observation_id"],
                            "binding_id": observed["binding_id"],
                        },
                    )
                    observed["evidence"] = pub.evidence(
                        {
                            "evidence_ref": {
                                "kind": "suggestions_ui",
                                "relative_path": path.relative_to(self.evidence_root).as_posix(),
                                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                "size_bytes": path.stat().st_size,
                                "captured_at": at.isoformat(),
                                "delete_after": (at + timedelta(days=7)).isoformat(),
                            }
                        }
                    )
                pub.state["suggestions_pack"] = enqueue_body(
                    lease.shard, words, observed, self.device_id
                )
                pub.save()
            receipt = self.center.request(
                "POST", "/keywords:enqueue", pub.state["suggestions_pack"]
            )
            pub.state["suggestions_committed"] = receipt
            pub.checkpoint()
        manager.call("action_hint", {"origin": "fresh"})
        actions.search(payload["keyword"], payload.get("sort_type", "general"))
        manager.call("confirm", {"capture_session_id": binding["capture_session_id"]})
        scope = min(segment_started + seconds, getattr(manager, "scope_deadline", float("inf")))
        from xhs_platform.mobile.goods.activation import activate
        binding = activate(manager, context, binding, pub, lease, budget, scope, actions.refresh,
                           recovery_deadline=getattr(actions, "recovery_deadline", None))
        pub.state["phase"] = "collecting"
        pub.save()
        return context, binding, scope

    def _details_visible(self, pub, actions):
        if (
            pub.state.get("detail_policy", "legacy_inline") != "legacy_inline"
            or not pub.state["details"]
        ):
            return
        obs = actions.step("ui.dump")
        if obs["page"]["page_type"] != self.result_page:
            raise CoreError("RESULT_PAGE_LOST", "technical", retryable=True)
        labels = set(texts(obs["xml"]))
        candidates = [
            (gid, item)
            for gid, item in pub.state["details"].items()
            if item["row"].get("title") in labels
        ]
        for gid, item in candidates:
            if (
                len(pub.confirmed) >= pub.lease.shard["payload_json"]["target"]
                and gid not in pub.confirmed
            ):
                continue
            event = pub.state["detail_sources"][item["source"]]
            try:
                result = self.detail_class(actions, pub).collect(item["row"], event)
                if result["status"] == "not_visible":
                    continue
                pub.state["details"].pop(gid, None)
                if gid in pub.confirmed and gid in pub.state["pending_sales_ids"]:
                    pub.state["pending_sales_ids"].remove(gid)
            except CoreError as exc:
                if exc.error.category not in ("business",):
                    raise
                pub.state["detail_results"][gid] = {"status": "failed", "code": exc.error.code}
                pub.state["details"].pop(gid, None)
            pub.save()

    def _process(self, event, pub, book, binding, context, actions):
        pub.validate_event(event, binding)
        key = book.key(event)
        if key in pub.state["processed_pages"]:
            # Normal UI repositions from a safe search entrance, but old business pages are restore_skip.
            self.manager.call("ack", {"context": asdict(context), "event_ids": [event["event_id"]]})
            return
        prior = pub.state.get("active_page")
        selected = book.select(event, pub.confirmed)
        if prior and book.key(prior["event"]) == key:
            pub.state["active_page"]["before"] = prior["before"]
        observations = []
        results = []
        evidence = pub.evidence(event)
        if pub.state.get("detail_policy", "legacy_inline") == "legacy_inline":
            pub.state["detail_sources"][key] = event
        for row in selected:
            gid = row["goods_id"]
            kind = qualification(row)
            if kind == "skip":
                if gid not in pub.state["low_sales_ids"]:
                    results.append(pub.skip(row, event))
                    pub.state["low_sales_ids"].append(gid)
                continue
            observations.append(pub.observation(row, event, evidence))
            if (
                pub.state.get("detail_policy", "legacy_inline") != "legacy_inline"
                and kind == "qualified"
            ):
                item = pub.state["seller_queue"].setdefault(
                    gid, {"status": "pending", "attempts": 0}
                )
                item["source"] = key
                if row.get("seller_id") and item.get("status") != "conflict":
                    item.update(status="succeeded", seller_id=row["seller_id"], method="list")
                elif (row.get("identity_evidence") or {}).get("error") == "SELLER_ID_CONFLICT":
                    item.update(status="conflict", code="SELLER_ID_CONFLICT")
            if kind == "pending_sales" and gid not in pub.state["pending_sales_ids"]:
                pub.state["pending_sales_ids"].append(gid)
            if (
                pub.state.get("detail_policy", "legacy_inline") == "legacy_inline"
                and any(
                    row.get(k) is None for k in ("sales", "title", "price", "link", "seller_id")
                )
                and pub.state["detail_results"].get(gid, {}).get("status") != "success"
            ):
                pub.state["details"][gid] = {"row": row, "source": key}
        # Resumed qualified IDs can still need their original detail; current UI confirms the card.
        pub.publish(
            observations,
            results,
            ack=lambda: self.manager.call(
                "ack", {"context": asdict(context), "event_ids": [event["event_id"]]}
            ),
        )
        if (observations or results) and pub.state.get("recovery", {}).get("status") in {
            "pending", "app_reopened", "capture_reopened"
        }:
            pub.state["recovery"].update(status="business_resumed", resumed_generation=pub.state["generation"],
                                         resumed_confirmed=len(pub.confirmed))
        self.hook("after_page_upload", pub)
        self._details_visible(pub, actions)
        book.finish(event, pub.confirmed)
        pub.state["phase"] = "collecting"
        pub.checkpoint()
        self.progress(self.summary(pub.state, pub.lease.shard))
        self.hook("after_page", pub)

    def _recover_capture(self, pub, lease, actions, budget, failure):
        code = failure.code if isinstance(failure, CaptureError) else failure.error.code
        allowed = {"CAPTURE_SIDECAR_UNAVAILABLE", "CAPTURE_CONTROL_UNAVAILABLE",
                   "CAPTURE_RENEW_FAILED", "CAPTURE_PROCESSING_TIMEOUT",
                   "CAPTURE_PROCESSING_BACKPRESSURE", "CAPTURE_NO_PROGRESS",
                   "CAPTURE_ACTIVATION_TIMEOUT"}
        record = recovery_record(pub.state)
        category = failure.category if isinstance(failure, CaptureError) else failure.error.category
        last = getattr(self.tools.session, "last_failure", None) or {}
        pure_read = (category == "technical" and not code.startswith("CAPTURE_")
                     and last.get("op") in {"observe", "probe"} and not last.get("dispatched"))
        if code in {"APP_STALL_SUSPECTED", "APP_STALL_CONFIRMED"} or pure_read:
            return restart_app(pub, actions, budget, self.manager,
                               lambda: self._open_capture(pub, lease, actions, budget), code)
        if code not in allowed or record["capture_count"] >= 1:
            raise failure
        lease.on_renew = None
        lease.check()
        record.update(capture_count=record["capture_count"]+1, status="pending", reason=code)
        pub.save()
        recover_pending(pub)
        if self.manager:
            self.manager.stop()
            self.manager = None
        pub.state["repositioned"] = True
        result = self._open_capture(pub, lease, actions, budget)
        record["status"] = "capture_reopened"
        pub.save()
        return result

    def execute(self, shard, lease):
        state = load_state(self.box, shard, self.device_id)
        pub = self.publisher_class(
            self.center,
            lease,
            self.box,
            self.device_id,
            state,
            self.evidence_root,
            self.evidence_prefix,
        )
        # Every action uses this real task context; no test context is used by production runner.
        self.tools.context = {"task_id": str(shard["task_id"]), "shard_id": str(shard["id"])}
        limits = Limits.model_validate(shard["payload_json"])
        budget = Budget(state, limits, pub.save)
        actions = self.actions_class(self.tools, lease, budget)
        book = self.book_class(state, limits.target)
        state["phase"] = "recovering"
        state["stop_reason"] = None
        for previous_attempt_error in ("cleanup_error", "resource_cleanup_error", "internal_error"):
            state.pop(previous_attempt_error, None)
        self.progress(self.summary(state, shard))
        error = None
        reason = None
        cleanup = True
        resources_ok = True
        try:
            lease.action("start")
            recover_pending(pub)
            if (
                (len(pub.confirmed) >= limits.target or state.get("list_done", False))
                and not state["details"]
                and (
                    not getattr(self, "requires_shop_header", False)
                    or state.get("shop_baseline_collected")
                )
            ):
                if state.get("active_page"):
                    book.finish(state["active_page"]["event"], pub.confirmed)
                    pub.checkpoint()
                raise CoreError("TARGET_REACHED", "business")
            try:
                context, binding, scope = self._open_capture(pub, lease, actions, budget)
            except (CaptureError, CoreError) as failure:
                context, binding, scope = self._recover_capture(pub, lease, actions, budget, failure)
            buffered = {}
            current_page = 0
            gap_started = None
            watch = ProgressWatch()
            while True:
                try:
                    lease.check()
                    if budget.remaining_seconds() <= 0:
                        raise CoreError("TIME_BUDGET", "business")
                    if time.monotonic() >= scope - 5:
                        lease.on_renew = None
                        self.manager.stop()
                        self.manager = None
                        context, binding, scope = self._open_capture(pub, lease, actions, budget)
                        buffered = {}
                        current_page = 0
                        gap_started = None
                        watch.page()
                    self.manager.check()
                    status = self.manager.call("status")
                    if status.get("last_error"):
                        raise status_error(status)
                    for event in self.manager.call("pull", {"context": asdict(context), "limit": 50})[
                        "events"
                    ]:
                        if event.get("event_type") in ("goods_list_parsed", "shop_metadata"):
                            buffered[event["request_page_key"]] = event
                    ready = sorted(
                        buffered.values(),
                        key=lambda e: (
                            int(e["context"]["page"]),
                            0 if e.get("event_type") == "shop_metadata" else 1,
                        ),
                    )
                    for event in ready:
                        page = int(event["context"]["page"])
                        if page > current_page + 1:
                            if gap_started is None:
                                gap_started = time.monotonic()
                            if time.monotonic() - gap_started > 30:
                                raise CoreError("CAPTURE_PAGE_GAP", "technical", retryable=True)
                            break
                        gap_started = None
                        self._process(event, pub, book, binding, context, actions)
                        watch.page()
                        current_page = max(current_page, page)
                        buffered.pop(event["request_page_key"], None)
                        if not event.get("payload", {}).get("goods"):
                            code = watch.classify(actions.step("ui.dump"),
                                pending=bool(self.box.pending(shard["id"])))
                            if code == "UI_END_REACHED":
                                reason = "ui_end_reached"
                                break
                        reason = book.stop_reason(pub.confirmed)
                        if (
                            reason
                            and getattr(self, "requires_shop_header", False)
                            and not state.get("shop_baseline_collected")
                        ):
                            reason = None
                        if reason:
                            break
                    if reason:
                        break
                    self._details_visible(pub, actions)
                    book.refresh(pub.confirmed)
                    reason = book.stop_reason(pub.confirmed)
                    if (
                        reason
                        and getattr(self, "requires_shop_header", False)
                        and not state.get("shop_baseline_collected")
                    ):
                        since = state.setdefault("waiting_for_shop_header", time.time())
                        if time.time() - since > 10:
                            raise CoreError("SHOP_BASELINE_MISSING", "business")
                        lease.cancel.wait(0.25)
                        continue
                    if reason:
                        if state.get("active_page") and reason == "target_reached":
                            book.finish(state["active_page"]["event"], pub.confirmed)
                            pub.checkpoint()
                        break
                    if watch.due():
                        observed = actions.step("ui.dump")
                        code = watch.classify(observed, pending=bool(self.box.pending(shard["id"])))
                        state["progress"] = watch.snapshot()
                        if code is None:
                            continue
                        raise CoreError(code, "business" if code == "UI_END_REACHED" else "technical",
                                        retryable=code != "UI_END_REACHED")
                    self.manager.call("action_hint", {"origin": "fresh"})
                    watch.swiped(actions.swipe())
                    state["resume_swipes"] = state.get("resume_swipes", 0) + 1
                    pub.save()
                    lease.cancel.wait(0.5)
                except (CaptureError, CoreError) as failure:
                    context, binding, scope = self._recover_capture(pub, lease, actions, budget, failure)
                    buffered, current_page, gap_started = {}, 0, None
                    watch.page()

        except CaptureError as exc:
            error = CoreError(
                exc.code,
                "technical"
                if exc.category not in ("risk", "conflict", "validation")
                else exc.category,
                retryable=exc.category == "technical",
            )
            reason = exc.code.lower()
        except CoreError as exc:
            error = exc
            reason = exc.error.code.lower()
            # Keep only the last failed UI observation in private evidence, never public logs.
            observed = getattr(self.tools.session, "last_observation", None)
            if observed and self.evidence_root is not None:
                from xhs_platform.mobile.capture.proxy import atomic_json, private_directory

                path = self.evidence_root / "failures" / (str(shard["attempt_id"]) + ".json")
                try:
                    private_directory(path.parent)
                    atomic_json(
                        path,
                        {
                            "code": exc.error.code,
                            "actions": actions.records[-12:],
                            "xml": observed.get("xml"),
                            "current": observed.get("after"),
                            "size": observed.get("size"),
                            "at": observed.get("captured_at"),
                        },
                    )
                    state["failure_evidence"] = path.relative_to(self.evidence_root).as_posix()
                except OSError:
                    state["failure_evidence_error"] = "EVIDENCE_WRITE_FAILED"
        except Exception as exc:  # noqa: BLE001 -- sanitized last boundary, always owned cleanup
            import traceback

            state["internal_error"] = {
                "type": type(exc).__name__,
                "frames": [
                    {"file": Path(f.filename).name, "function": f.name, "line": f.lineno}
                    for f in traceback.extract_tb(exc.__traceback__)
                ],
            }
            error = CoreError("COLLECTOR_INTERNAL_ERROR", "technical")
            reason = "collector_internal_error"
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
            # Normal cleanup has a separate finite action bound; never continues collecting.
            try:
                if self.tools.session.quarantined and error and error.error.category == "technical":
                    # No unknown dispatched effect: reconcile one interrupted read under the same device lock.
                    Actions(self.tools).step("device.connect", reconcile=True)
                if self.tools.session.quarantined:
                    resources_ok = cleanup = False
                elif actions.records:
                    # A recovered, already-complete attempt has no UI effects to undo.
                    # Use separate cleanup actions so pause/expired business budgets cannot cancel recovery.
                    cleanup = self.actions_class(self.tools).home() and cleanup
            except CoreError as cleanup_error:
                state["cleanup_error"] = cleanup_error.json()
                cleanup = False
            resources_ok = resources_ok and not self.tools.session.quarantined
            budget.pause()
        if (
            state.get("detail_policy", "legacy_inline") != "legacy_inline"
            and cleanup
            and (error is None or error.error.category == "business")
            and not lease.cancel.is_set()
        ):
            from xhs_platform.mobile.goods.seller_completion import complete

            state["list_done"] = True
            state.setdefault("list_stop_reason", reason)
            reason = state["list_stop_reason"]
            state["stage"] = "settle_list"
            try:
                pub.checkpoint()
                complete(pub, actions, self.seller_probe_factory)
                state["stage"] = "finish"
                error = None
            except CoreError as exc:
                error = exc
                state["supplement_stop_reason"] = exc.error.code
            except Exception:  # noqa: BLE001 -- sanitized owned executor boundary
                error = CoreError("SELLER_COMPLETION_INTERNAL_ERROR", "technical")
            finally:
                try:
                    if actions.records:
                        cleanup = self.actions_class(self.tools).home() and cleanup
                except CoreError as exc:
                    state["cleanup_error"] = exc.json()
                    cleanup = False
                budget.pause()
        state["stop_reason"] = reason
        state["last_error"] = error.json() if error and error.error.category != "business" else None
        state["phase"] = "stopped"
        pub.save()
        resources_ok = resources_ok and not self.tools.session.quarantined
        state["cleanup"] = {"resources_ok": resources_ok, "ui_home_ok": cleanup,
                            "resource_error":state.get("resource_cleanup_error"),
                            "ui_error":state.get("cleanup_error")}
        blocked = not resources_ok or (
            error is not None
            and (
                error.error.category in ("risk", "conflict")
                or reason in ("lease_lost", "capture_renew_failed", "collector_internal_error")
            )
        )
        try:
            live = lease.poll()
            if live["status"] == "running" and not lease.cancel.is_set():
                pub.checkpoint()
                if not resources_ok:
                    lease.action(
                        "fail",
                        error={
                            "code": "CLEANUP_CONFLICT",
                            "category": "risk",
                            "message": "Owned resource recovery incomplete",
                            "retryable": False,
                        },
                    )
                elif error and error.error.category not in ("business",):
                    failures = state.setdefault("errors_by_code", {})
                    failures[error.error.code] = failures.get(error.error.code, 0) + 1
                    pub.checkpoint()
                    value = error.json()
                    value["retryable"] = value["retryable"] and failures[error.error.code] < 2
                    lease.action("fail", error=value)
                elif self.box.pending(shard["id"]):
                    lease.action(
                        "fail",
                        error={
                            "code": "OUTBOX_PENDING",
                            "category": "technical",
                            "message": "Unconfirmed packets retained",
                            "retryable": False,
                        },
                    )
                    blocked = True
                elif getattr(self, "requires_shop_header", False) and not state.get(
                    "shop_baseline_collected"
                ):
                    lease.action(
                        "fail",
                        error={
                            "code": "SHOP_BASELINE_MISSING",
                            "category": "business",
                            "message": "Goods retained, required shop baseline missing",
                            "retryable": False,
                        },
                    )
                elif state.get("detail_policy") == "identity_only" and any(
                    state.get("seller_queue", {}).get(gid, {}).get("status") != "succeeded"
                    for gid in pub.confirmed
                ):
                    lease.action(
                        "fail",
                        error={
                            "code": "SELLER_ID_INCOMPLETE",
                            "category": "business",
                            "message": "Qualified goods retained with unresolved seller identities",
                            "retryable": False,
                        },
                    )
                elif state.get("detail_policy", "legacy_inline") == "legacy_inline" and (
                    state["details"]
                    or any(v["status"] == "failed" for v in state["detail_results"].values())
                ):
                    lease.action(
                        "fail",
                        error={
                            "code": "DETAIL_INCOMPLETE",
                            "category": "business",
                            "message": "Qualified facts retained with unresolved details",
                            "retryable": False,
                        },
                    )
                else:
                    lease.action("complete")
            elif live["status"] == "running" and reason == "shutdown":
                lease.action(
                    "fail",
                    error={
                        "code": "PROCESS_INTERRUPTED",
                        "category": "technical",
                        "message": "Collector stopped after checkpoint",
                        "retryable": True,
                    },
                )
        except CoreError:
            blocked = True
        self.progress(self.summary(state, shard) | {"device_blocked": blocked})
        return self.summary(state, shard) | {"device_blocked": blocked, "cleanup_ok": cleanup,
                                               "resource_cleanup_ok": resources_ok,
                                               "cleanup": state["cleanup"]}
