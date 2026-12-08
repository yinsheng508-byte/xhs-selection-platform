"""Single managed anonymous HTTP monitor worker using C2 leases."""

import argparse
import asyncio
import json
import os
import random
import signal
import socket
from contextvars import ContextVar
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.core.config import load_settings
from xhs_platform.db.task_schema import shards
from xhs_platform.monitoring.covers import fetch_cover, record_cover
from xhs_platform.monitoring.fetchers.goods import fetch_goods
from xhs_platform.monitoring.fetchers.http import browser_headers
from xhs_platform.monitoring.fetchers.shops import fetch_shop
from xhs_platform.monitoring.identities import IdentityUnavailable
from xhs_platform.monitoring.observations import record_result
from xhs_platform.monitoring.parsers.goods import parse_goods
from xhs_platform.monitoring.parsers.shops import parse_shop
from xhs_platform.monitoring.schema import (
    goods_images,
    goods_monitor_targets,
    monitor_access_budget,
    shop_monitor_targets,
)
from xhs_platform.tasks import service
from xhs_platform.workbench import enrichment
from xhs_platform.workbench.service import reconcile

_request_target = ContextVar("monitor_request_target", default=None)

# Soft-risk codes: cold-start / session-aging 461 signals. These cool down
# with growing backoff and unlimited retries, never a permanent block.
SOFT_RISK_CODES = ("MONITOR_ACCESS_BLOCKED", "MONITOR_SESSION_RESTRICTED")

# Transient technical failures (browser close timeout, session refresh failure,
# empty identity pool, etc.) are local infrastructure hiccups, not platform
# bans. They must cool down for a bounded interval and retry automatically —
# writing blocked=True here parks the whole collection forever (the 3-day
# outage on 2026-11-20/23 was caused by exactly this).
TECHNICAL_RETRY_SECONDS = 60


class MonitorStopping(Exception):
    pass


class BudgetExhausted(Exception):
    def __init__(self, retry_at, code="MONITOR_BUDGET_EXHAUSTED"):
        self.retry_at = retry_at
        self.code = code


class AccessGate:
    """One bounded budget shared by both target types and cover fetches."""

    def __init__(
        self, engine, *, max_inflight=10, hourly_limit=120, round_limit=200, jitter=(0.1, 0.3), daily_limit=None
    ):
        if not 1 <= max_inflight <= 128 or hourly_limit < 1 or round_limit < 1:
            raise ValueError("Finite access limits required")
        self.engine = engine
        self.semaphore = asyncio.Semaphore(max_inflight)
        self.start_lock = asyncio.Lock()
        self.hourly_limit = hourly_limit
        self.round_remaining = round_limit
        self.jitter = jitter
        self.daily_limit = daily_limit
        self.max_inflight = max_inflight
        self.stop_event = None
        self.halted = False
        self.assets_halted = False
        self.access_state = None
        self.deadline = None

    def stopped(self):
        return (self.halted or self.deadline is not None and monotonic() >= self.deadline
                or self.stop_event and self.stop_event.is_set()
                or self.access_state and self.access_state.outcome())

    def reserve(self):
        with self.engine.begin() as conn:
            at = conn.scalar(select(func.clock_timestamp()))
            local = at.astimezone(ZoneInfo("Asia/Shanghai"))
            day_start = datetime.combine(local.date(), time(), ZoneInfo("Asia/Shanghai"))
            if self.daily_limit is not None:
                local = at.astimezone(ZoneInfo("Asia/Shanghai"))
                day_start = datetime.combine(local.date(), time(), ZoneInfo("Asia/Shanghai"))
                conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("monitor-day:" + str(local.date())))))
                used = conn.scalar(select(func.coalesce(func.sum(monitor_access_budget.c.requests_used), 0)).where(monitor_access_budget.c.window_start >= day_start))
                if used >= self.daily_limit:
                    raise BudgetExhausted(day_start + timedelta(days=1))
            window = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
            conn.execute(
                insert(monitor_access_budget)
                .values(window_start=window)
                .on_conflict_do_nothing(index_elements=["window_start"])
            )
            budget = (
                conn.execute(
                    select(monitor_access_budget)
                    .where(monitor_access_budget.c.window_start == window)
                    .with_for_update()
                )
                .mappings()
                .one()
            )
            if budget["requests_used"] >= self.hourly_limit:
                raise BudgetExhausted(window + timedelta(hours=1))
            if self.round_remaining < 1:
                raise BudgetExhausted(at, "MONITOR_ROUND_YIELD")
            target = _request_target.get()
            if target:
                from xhs_platform.db.catalog_schema import operation_audits as audits

                key = f"{local.date()}:{target[0]}:{target[1]}"
                conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("monitor-target:" + key))))
                used = conn.scalar(select(func.count()).select_from(audits).where(
                    audits.c.operation_type == "monitor_target_request_reserved", audits.c.target_ref == key))
                if used >= 20:
                    raise BudgetExhausted(day_start + timedelta(days=1), "MONITOR_TARGET_BUDGET_EXHAUSTED")
                conn.execute(insert(audits).values(operation_type="monitor_target_request_reserved",
                    actor_type="system", target_type=target[0], target_ref=key,
                    summary="{}", affected_rows=1, result="success"))
            conn.execute(
                update(monitor_access_budget)
                .where(monitor_access_budget.c.id == budget["id"])
                .values(requests_used=budget["requests_used"] + 1)
            )
            self.round_remaining -= 1

    def request_event(self, phase, http_status=None):
        """Application dispatch/response counts, distinct from conservative reservations."""
        target = _request_target.get()
        if not target or self.engine is None:
            return
        from xhs_platform.db.catalog_schema import operation_audits as audits

        with self.engine.begin() as conn:
            conn.execute(insert(audits).values(operation_type="monitor_http_" + phase,
                actor_type="system", target_type=target[0], target_ref=target[1],
                summary=json.dumps({"http_status": http_status}), affected_rows=1, result="success"))

    async def request_start(self):
        """Reserve and pace one actual request, including a transport retry.

        The budget reservation stays inside ``start_lock`` (its DB writes are
        already serialized by advisory locks, but the lock also avoids
        cross-coroutine contention on the budget row). The pacing sleep is kept
        *outside* the lock so concurrent transports pace in parallel instead of
        serializing behind a single jitter wait — this is what lets
        ``max_inflight > 1`` actually overlap without removing the per-request
        inter-request delay that keeps the access rhythm conservative.
        """
        if self.stopped():
            raise MonitorStopping()
        async with self.start_lock:
            if self.stopped():
                raise MonitorStopping()
            self.reserve()
        await asyncio.sleep(random.uniform(*self.jitter))
        if self.stopped():
            raise MonitorStopping()

    async def call(self, fetch, *args, **kwargs):
        if self.stopped():
            raise MonitorStopping()
        async with self.semaphore:
            await self.request_start()
            return await fetch(*args, **kwargs)


def defer_budget(conn, leased, agent_id, retry_at, code="MONITOR_BUDGET_EXHAUSTED"):
    task, shard = service.lock_shard(conn, leased["id"], monitor_control=True)
    service.fence(conn, task, shard, agent_id, leased["lease_token"], leased["attempt_id"])
    service.close_attempt(conn, shard, code)
    kind = shard["payload_json"]["target_type"]
    target_table = goods_monitor_targets if kind == "goods" else shop_monitor_targets
    key = "goods_id" if kind == "goods" else "seller_id"
    remaining = set(shard["payload_json"]["target_ids"]) - set(
        shard["checkpoint_json"].get("confirmed_ids", [])
    )
    if remaining and code not in ("MONITOR_WORKER_STOPPED", "MONITOR_QUANTUM_YIELD"):
        conn.execute(
            update(target_table)
            .where(target_table.c[key].in_(remaining))
            .values(next_retry_at=retry_at, last_failure_code=code)
        )
    conn.execute(
        update(shards)
        .where(shards.c.id == shard["id"])
        .values(
            status="retry_wait",
            available_at=retry_at,
            last_error={"code": code, "category": "technical"},
            **service.clear_lease(),
        )
    )
    service.aggregate(conn, task["id"])


def mark_skipped(conn, leased, agent_id, target_id):
    task, shard = service.lock_shard(conn, leased["id"], monitor_control=True)
    service.fence(conn, task, shard, agent_id, leased["lease_token"], leased["attempt_id"])
    confirmed = list(shard["checkpoint_json"].get("confirmed_ids", []))
    if target_id in confirmed:
        return
    confirmed.append(target_id)
    conn.execute(
        update(shards)
        .where(shards.c.id == shard["id"])
        .values(
            checkpoint_json={**shard["checkpoint_json"], "confirmed_ids": confirmed},
            checkpoint_revision=shard["checkpoint_revision"] + 1,
            skip_count=shard["skip_count"] + 1,
        )
    )


async def _cover_if_needed(engine, client, gate, goods_id, url, data_root):
    if gate.assets_halted:
        return
    with engine.begin() as conn:
        image = (
            conn.execute(select(goods_images).where(goods_images.c.goods_id == goods_id))
            .mappings()
            .first()
        )
    if image is None or image["download_status"] == "saved":
        return
    url = url or image["source_url"]
    if not url:
        with engine.connect() as conn:
            url = enrichment.cover_url(conn, goods_id, data_root)
    if not url:
        with engine.begin() as conn:
            record_cover(conn, goods_id, error_code="MISSING_URL")
        return
    with engine.begin() as conn:
        conn.execute(update(goods_images).where(goods_images.c.goods_id == goods_id).values(source_url=url))
    try:
        image_file = await gate.call(fetch_cover, client, goods_id, url, data_root)
    except (CoreError, httpx.HTTPError, TimeoutError) as exc:
        error_code = exc.error.code if isinstance(exc, CoreError) else "MONITOR_COVER_FETCH_FAILED"
        if isinstance(exc, CoreError) and exc.error.category == "risk":
            # CDN restrictions pause assets for this shard, not the independent sales fact.
            gate.assets_halted = True
            print(json.dumps({"event": "monitor_asset_paused", "error_code": error_code}), flush=True)
        with engine.begin() as conn:
            record_cover(conn, goods_id, error_code=error_code)
    else:
        with engine.begin() as conn:
            record_cover(conn, goods_id, result=image_file)


async def process_shard(engine, client, gate, leased, agent_id, data_root, access_state=None):
    gate.access_state = access_state
    gate.deadline = monotonic() + 60
    shard_id, token, attempt_id = leased["id"], leased["lease_token"], leased["attempt_id"]
    kind = leased["payload_json"]["target_type"]
    fetch = fetch_goods if kind == "goods" else fetch_shop
    parse = parse_goods if kind == "goods" else parse_shop
    from xhs_platform.monitoring.journal import ResponseJournal
    journal = ResponseJournal(data_root / "monitor" / "responses")
    network_targets = set()

    def notice_risk(code):
        gate.halted = True
        if access_state:
            if code in SOFT_RISK_CODES:
                # Soft risk: cold-start / session-aging 461. Cool down + rebuild
                # a fresh session, never write a permanent block.
                access_state.cooldown_soft_risk(
                    code, str(attempt_id), (60, 120, 300, 600, 1200)
                )
            else:
                # Transient technical failure (browser close timeout, session
                # refresh failure, …): bounded cooldown + automatic retry, never
                # a permanent block. Only RATE_LIMITED keeps a long backoff.
                access_state.write(
                    code,
                    seconds=1800 if code in ("RATE_LIMITED", "MONITOR_RATE_LIMITED")
                    else TECHNICAL_RETRY_SECONDS,
                )

    if hasattr(client, "on_risk"):
        client.on_risk = notice_risk
    if hasattr(client, "before_retry"):
        client.before_retry = gate.request_start
    if hasattr(client, "on_request"):
        client.on_request = lambda: gate.request_event("dispatched")
        client.on_response = lambda status: gate.request_event("response", status)
    with engine.begin() as conn:
        service.shard_action(conn, shard_id, agent_id, token, "start", f"start-{attempt_id}")
    targets = list(leased["remaining_ids"])
    if kind == "goods":
        # Confirmed product facts may still have an interrupted image download.
        with engine.connect() as conn:
            pending_images = conn.scalars(select(goods_images.c.goods_id).where(goods_images.c.goods_id.in_(leased["payload_json"]["target_ids"]), goods_images.c.download_status.in_(["pending", "failed"])))
            targets = list(dict.fromkeys(targets + list(pending_images)))
    # Batch ceiling. A larger per-shard batch amortizes the fixed claim/renew/
    # reconcile cost across more fetches; shards hold ~100 targets each and the
    # lease is renewed every 15s by the heartbeat task (not just per fetch), so
    # a full ~100-target batch stays safely inside the lease window while cutting
    # shard-switch idle time (50 -> 100 roughly halves the claim/reconcile count).
    targets = targets[:max(200, gate.max_inflight * 4)]
    async def inspect(target_id):
        target_table = goods_monitor_targets if kind == "goods" else shop_monitor_targets
        key = "goods_id" if kind == "goods" else "seller_id"
        with engine.connect() as conn:
            active = conn.scalar(
                select(target_table.c.status).where(target_table.c[key] == target_id)
            )
        if active != "active":
            return "skip", target_id
        with engine.connect() as conn:
            is_cached = enrichment.cached(conn, kind, target_id)
        if is_cached:
            if kind == "goods":
                await _cover_if_needed(engine, client, gate, target_id, None, data_root)
            return "skip", target_id
        with engine.connect() as conn:
            embedded = enrichment.embedded_shop(conn, target_id, data_root) if kind == "shop" else None
        if embedded:
            from xhs_platform.monitoring.models import FetchResponse
            body, result = embedded
            return target_id, FetchResponse(kind, target_id, body, result.fetch_metadata), result
        try:
            try:
                response = journal.get(leased["task_id"], attempt_id, kind, target_id)
            except (OSError, ValueError, RuntimeError):
                # A stale/corrupt receipt is a per-target problem, not a shared
                # session failure. Quarantine it (preserving evidence for offline
                # reconciliation) and re-fetch this target instead of halting the
                # whole shard.
                journal.quarantine(leased["task_id"], kind, target_id)
                response = None
            if response is None:
                async def capture():
                    try:
                        with journal.reservation():
                            response = await fetch(client, target_id)
                            network_targets.add(target_id)
                            journal.put(leased["task_id"], attempt_id, response)
                            return response
                    except (OSError, RuntimeError):
                        notice_risk("MONITOR_RESPONSE_JOURNAL_UNAVAILABLE")
                        raise MonitorStopping() from None
                request_token = _request_target.set((kind, target_id))
                try:
                    response = await gate.call(capture)
                finally:
                    _request_target.reset(request_token)
        except IdentityUnavailable as exc:
            from xhs_platform.contracts.core import Error
            from xhs_platform.monitoring.models import FetchMetadata, FetchResponse
            response = FetchResponse(kind, target_id, b'', FetchMetadata(finished_at=datetime.now(UTC)), Error(code=exc.code, category='risk' if exc.code == 'MONITOR_SESSION_RESTRICTED' else 'technical', message=exc.code, retryable=exc.code != 'MONITOR_SESSION_RESTRICTED'))
        result = parse(response)
        if result.error and result.error.code == 'MONITOR_UNKNOWN_BUSINESS_ERROR':
            result.status = 'risk'
            result.error = result.error.model_copy(update={'category':'risk','retryable':False})
        from xhs_platform.monitoring.fetchers.browser import fallback
        from xhs_platform.monitoring.parsers.common import failure
        if kind == "shop" and result.payload and (result.payload.sales.precision != "exact" or result.payload.fans.precision != "exact"):
            result = failure(kind, target_id, result.fetch_metadata, result.parser_version, "MONITOR_SHOP_FIELDS_INCOMPLETE")
        with engine.begin() as conn:
            service.shard_action(conn, shard_id, agent_id, token, "renew", f"fetch-{attempt_id}-{target_id}")
        if not hasattr(client, "fetch_target"):
            original_response = response
            response, result = await fallback(gate, response, result, parse)
            if response is not original_response:
                try:
                    journal.put(leased["task_id"], attempt_id, response)
                except (OSError, RuntimeError):
                    notice_risk("MONITOR_RESPONSE_JOURNAL_UNAVAILABLE")
                    raise MonitorStopping() from None
        # A parsed page with missing sales is not an initial sales baseline.
        if result.payload and (result.payload.sales.value is None or kind == "shop" and (result.payload.sales.precision != "exact" or result.payload.fans.precision != "exact")):
            result = failure(kind, target_id, result.fetch_metadata, result.parser_version, "MONITOR_BASELINE_MISSING")
        return target_id, response, result

    pending = [asyncio.create_task(inspect(target_id)) for target_id in targets]
    covers = []
    risk = retry = deferred = None
    risk_metadata = None
    stopped = False
    try:
        for finished in asyncio.as_completed(pending):
            try:
                item = await finished
            except MonitorStopping:
                stopped = True
                continue
            except BudgetExhausted as exc:
                deferred = exc
                continue
            if item[0] == "skip":
                with engine.begin() as conn:
                    mark_skipped(conn, leased, agent_id, item[1])
                continue
            target_id, response, result = item
            with engine.begin() as conn:
                service.shard_action(conn, shard_id, agent_id, token, "renew", f"record-{attempt_id}-{target_id}")
                observation_id = record_result(conn, result, shard_id=shard_id, agent_id=agent_id,
                              token=token, attempt_id=attempt_id, body=response.body,
                              evidence_root=data_root)
            if access_state and target_id in network_targets and result.status in ("success", "partial_success"):
                access_state.recovered_fact(f"{kind}:{observation_id}", object_key=f"{kind}:{target_id}")
            journal.ack(leased["task_id"], kind, target_id)
            from xhs_platform.monitoring.growth_jobs import process_pending
            process_pending(engine,data_root,limit=10,reference=(kind,observation_id))
            if result.status == "risk":
                gate.halted = True
                for pending_read in pending:
                    if not pending_read.done():
                        pending_read.cancel()
                risk = result.error
                risk_metadata = result.fetch_metadata
                limited = risk.code in ('RATE_LIMITED','MONITOR_RATE_LIMITED')
                if access_state:
                    if risk.code in SOFT_RISK_CODES and hasattr(client, "fetch_target"):
                        access_state.cooldown_soft_risk(
                            risk.code, str(attempt_id), (60, 120, 300, 600, 1200)
                        )
                    else:
                        access_state.write(
                            risk.code,
                            seconds=(risk_metadata.retry_after_seconds or 1800)
                            if limited
                            else TECHNICAL_RETRY_SECONDS,
                        )
                break
            if result.status == "unavailable":
                # The verified item is unavailable, not the shared session.
                # Retain its failed observation, resolve it as skipped and
                # let other targets in this shard continue normally.
                with engine.begin() as conn:
                    mark_skipped(conn, leased, agent_id, target_id)
                continue
            if result.status == "failed":
                retry = result.error
                if retry.code in ('MONITOR_SESSION_REFRESH_FAILED', 'MONITOR_SESSION_EMPTY', 'MONITOR_IDENTITY_UNAVAILABLE'):
                    # This is shared session infrastructure, not 100 independent goods errors.
                    gate.halted = True
                    for pending_read in pending:
                        if not pending_read.done():
                            pending_read.cancel()
                    if access_state:
                        # Session refresh failure is a transient technical fault,
                        # not a platform ban — bounded cooldown + retry, never
                        # a permanent block.
                        access_state.write(retry.code, seconds=TECHNICAL_RETRY_SECONDS)
                    break
            elif kind == "goods":
                covers.append(asyncio.create_task(_cover_if_needed(
                    engine, client, gate, target_id, result.payload.cover_url, data_root)))
        if covers:
            cover_outcomes = await asyncio.gather(*covers, return_exceptions=True)
            for outcome in cover_outcomes:
                if isinstance(outcome, MonitorStopping):
                    stopped = True
                elif isinstance(outcome, BudgetExhausted):
                    deferred = outcome
                elif isinstance(outcome, Exception):
                    raise outcome
    finally:
        for item in pending + covers:
            if not item.done():
                item.cancel()
        await asyncio.gather(*(pending + covers), return_exceptions=True)
    if risk or retry:
        error = risk or retry
        recovery = access_state.read() if access_state else {}
        soft_risk = (hasattr(client, "fetch_target") and risk is not None
                     and error.code in SOFT_RISK_CODES)
        cold_recovery = (soft_risk and not recovery.get("blocked", True)
                         and recovery.get("soft_risk", {}).get("incident") == str(attempt_id))
        retry_after = (max(1, int((datetime.fromisoformat(recovery["retry_at"])
                       - datetime.now(UTC)).total_seconds()) + 1) if cold_recovery
                       else risk_metadata.retry_after_seconds if risk_metadata else None)
        with engine.begin() as conn:
            action = service.shard_action(conn, shard_id, agent_id, token, "fail",
                                          f"fail-{attempt_id}", {"error": error.model_dump(mode="json"),
                                          "monitor_retry_after_seconds": retry_after,
                                          "monitor_http_status": risk_metadata.http_status if risk_metadata else None,
                                          "monitor_http_461_recovery": cold_recovery,
                                          "monitor_recovery_attempt": recovery.get("soft_risk", {}).get("recoveries", 0)})
        attention = risk is not None and not cold_recovery and (
            error.code not in ("RATE_LIMITED", "MONITOR_RATE_LIMITED")
            or action["status"] == "paused"
        )
        if attention and access_state and not soft_risk:
            access_state.write(error.code)
        return {"status": action["status"], "error_code": error.code,
                "requires_attention": attention}
    if stopped:
        quantum = gate.deadline is not None and monotonic() >= gate.deadline
        with engine.begin() as conn:
            defer_budget(conn, leased, agent_id, datetime.now(UTC),
                         code="MONITOR_QUANTUM_YIELD" if quantum else "MONITOR_WORKER_STOPPED")
        return {"status": "yielded" if quantum else "stopped", "processed": len(targets)}
    if deferred:
        with engine.begin() as conn:
            defer_budget(conn, leased, agent_id, deferred.retry_at, code=deferred.code)
        return {"status": "budget_exhausted", "retry_at": deferred.retry_at}

    with engine.begin() as conn:
        current = conn.execute(select(shards).where(shards.c.id == shard_id)).mappings().one()
        remaining = set(leased["payload_json"]["target_ids"]) - set(current["checkpoint_json"].get("confirmed_ids", []))
        if remaining:
            defer_budget(conn, leased, agent_id, datetime.now(UTC), code="MONITOR_QUANTUM_YIELD")
            return {"status": "yielded", "processed": len(targets)}

    with engine.begin() as conn:
        action = service.shard_action(
            conn, shard_id, agent_id, token, "complete", f"complete-{attempt_id}"
        )
    return {"status": action["status"], "processed": len(targets)}


async def run_leased(engine, client, gate, leased, agent_id, data_root, *, access_state=None, stop_event=None, drain_timeout=30, heartbeat_interval=15):
    """Renew while network/browser/drain waits; cancellation cannot release another lease."""
    gate.stop_event = stop_event
    work = asyncio.create_task(process_shard(engine, client, gate, leased, agent_id, data_root, access_state=access_state))
    async def heartbeat():
        sequence = 0
        while True:
            await asyncio.sleep(heartbeat_interval)
            with engine.begin() as conn:
                service.shard_action(conn, leased['id'], agent_id, leased['lease_token'], 'renew', f"heartbeat-{leased['attempt_id']}-{sequence}")
            from xhs_platform.monitoring.status import write_status
            write_status(data_root / "monitor" / "worker-heartbeat.json", {"at": datetime.now(UTC).isoformat(), "mode": "processing"})
            sequence += 1
    from xhs_platform.monitoring.status import write_status
    write_status(data_root / "monitor" / "worker-heartbeat.json", {"at": datetime.now(UTC).isoformat(), "mode": "processing"})
    pulse = asyncio.create_task(heartbeat())
    stopping = asyncio.create_task(stop_event.wait()) if stop_event is not None else None
    try:
        waiting = [work, pulse] + ([stopping] if stopping else [])
        done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        if pulse in done:
            try:
                pulse.result()  # A lost lease cancels the owned HTTP work below.
            except CoreError as exc:
                if exc.error.code in ("TASK_NOT_WRITABLE", "LEASE_LOST", "STATE_TRANSITION_INVALID"):
                    if work in done or work.done():
                        return work.result()
                    return {"status": "lease_lost", "error_code": exc.error.code}
                raise
        if work in done:
            return work.result()
        try:
            return await asyncio.wait_for(asyncio.shield(work), timeout=drain_timeout)
        except TimeoutError:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            with engine.begin() as conn:
                defer_budget(conn, leased, agent_id, datetime.now(UTC), code="MONITOR_WORKER_STOPPED")
            return {'status':'stopped','reason':'drain_timeout'}
    finally:
        for task in [work, pulse, stopping]:
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in [work, pulse, stopping] if task is not None), return_exceptions=True)


async def run_once(engine, *, data_root=Path("data"), gate=None, client=None, instance=None, task_id=None, access_state=None, stop_event=None, drain_timeout=30, heartbeat_interval=15):
    from xhs_platform.monitoring.growth_jobs import process_pending
    process_pending(engine,data_root,limit=100)
    gate = gate or AccessGate(engine)
    instance = instance or f"monitor:{socket.gethostname()}"
    with engine.connect() as authority:
        if not authority.scalar(
            select(func.pg_try_advisory_lock(func.hashtext("monitor-worker-global")))
        ):
            return {"status": "another_worker_active"}
        try:
            from xhs_platform.monitoring.retention import expire_bodies
            expired = expire_bodies(engine, data_root)
            if expired["deleted"]:
                print(json.dumps({"event": "monitor_body_expiry", **expired}), flush=True)
            if access_state and (outcome := access_state.outcome()):
                return outcome
            with engine.begin() as conn:
                reconcile(conn)
                agent_id = service.register(
                    conn,
                    instance,
                    socket.gethostname(),
                    "monitor-worker",
                    "1",
                    ["web_monitor"],
                    ["monitor"],
                )
                leased = service.claim(conn, agent_id, "web_monitor", "monitor", task_id=task_id, monitor_fair=True)
            if leased is None:
                return {"status": "idle"}
            if client is not None:
                outcome = await run_leased(engine, client, gate, leased, agent_id, data_root, access_state=access_state, stop_event=stop_event, drain_timeout=drain_timeout, heartbeat_interval=heartbeat_interval)
                with engine.begin() as conn:
                    reconcile(conn)
                return outcome
            async with httpx.AsyncClient(
                proxy=os.environ.get("HTTPS_PROXY"), trust_env=False, timeout=30
            ) as owned_client:
                outcome = await run_leased(engine, owned_client, gate, leased, agent_id, data_root, access_state=access_state, stop_event=stop_event, drain_timeout=drain_timeout, heartbeat_interval=heartbeat_interval)
                with engine.begin() as conn:
                    reconcile(conn)
                return outcome
        finally:
            authority.scalar(
                select(func.pg_advisory_unlock(func.hashtext("monitor-worker-global")))
            )


async def serve(engine, *, data_root, max_inflight, hourly_limit, round_limit, once=False, jitter=(0.1, 0.3), identity_pool=None, daily_limit=None, access_state=None, drain_timeout=30, plan_in_worker=True, keep_alive_paused=False, task_id=None):

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, stop.set)
    last_report = 0.0
    while not stop.is_set():
        if identity_pool:
            # Expired cooldown must retire/reset a halted browser before claim.
            # Otherwise its first request turns recovery into SESSION_RESTRICTED.
            await identity_pool.close_retired_clients()
        from xhs_platform.monitoring.runs import create_due
        if plan_in_worker and task_id is None and not (access_state and access_state.user_held()):
            with engine.begin() as conn:
                for kind in ("goods", "shop"):
                    create_due(conn, kind=kind)
        result = await run_once(
            engine,
            data_root=data_root,
            client=identity_pool,
            task_id=task_id,
            access_state=access_state,
            stop_event=stop, drain_timeout=drain_timeout,
            gate=AccessGate(
                engine,
                max_inflight=max_inflight,
                hourly_limit=hourly_limit,
                round_limit=round_limit,
                jitter=jitter,
                daily_limit=daily_limit,
            ),
        )
        from xhs_platform.monitoring.status import write_status
        write_status(data_root / "monitor" / "worker-heartbeat.json", {"at": datetime.now(UTC).isoformat(), "mode": result["status"]})
        if identity_pool:
            await identity_pool.close_retired_clients()
        print(json.dumps(result, default=str), flush=True)
        if monotonic() - last_report >= 5 or result.get("requires_attention"):
            from xhs_platform.monitoring.status import collect_status, write_status
            try:
                snapshot = collect_status(engine, access_state=access_state, identities=identity_pool.summary() if identity_pool else None)
                write_status(data_root / "monitor" / "status.json", snapshot)
                if snapshot['alerts']:
                    print(json.dumps({'event':'monitor_alert','codes':snapshot['alerts']}), flush=True)
            except Exception as exc:
                print(json.dumps({'event':'monitor_telemetry_failed','type':type(exc).__name__}), flush=True)
            last_report = monotonic()
        if result.get("requires_attention") and not keep_alive_paused:
            return result  # A normal exit prevents automatic restart into more target visits.
        if once:
            return result
        if result["status"] in ("idle", "another_worker_active", "cooldown", "access_paused", "user_hold"):
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                pass
    return {"status": "stopped"}


def main():
    parser = argparse.ArgumentParser(description="Run bounded monitoring shards")
    parser.add_argument("--data-root", type=Path, default=None)
    parser.add_argument("--hourly-limit", type=int, default=None)
    parser.add_argument("--round-limit", type=int, default=None)
    parser.add_argument("--max-inflight", type=int, default=None)
    parser.add_argument("--once", action="store_true", help="Process one shard and exit")
    from uuid import UUID
    parser.add_argument("--task-id", type=UUID, help="Only the specified finite validation task")
    args = parser.parse_args()
    if args.task_id and not args.once:
        parser.error("--task-id requires --once")
    settings = load_settings()
    os.environ["XHS_MONITOR_SCHEDULE_HOUR"] = str(settings.monitor_schedule_hour)
    from xhs_platform.monitoring.fetchers.http import BROWSER_HEADERS
    BROWSER_HEADERS.update(browser_headers(settings.monitor_ua_platform))
    os.environ["XHS_MONITOR_BROWSER_FALLBACK"] = str(settings.monitor_browser_fallback).lower()
    proxies = settings.monitor_proxies
    if settings.monitor_http_proxy:
        # Legacy single-proxy path: keep the process-wide HTTPS_PROXY for any
        # fallback path that does not go through the identity pool.
        os.environ["HTTPS_PROXY"] = settings.monitor_http_proxy.get_secret_value()
    engine = create_engine(settings.database_url.get_secret_value(), pool_size=3, max_overflow=0,
                           pool_timeout=3, connect_args={"connect_timeout":3,
                           "options":"-c statement_timeout=10000"})
    from xhs_platform.monitoring.access_state import AccessState
    access_state = AccessState(settings.monitor_access_state)
    identity_pool = None
    if settings.monitor_transport == "browser_page":
        from xhs_platform.monitoring.fetchers.browser_page import BrowserPageTransport
        identity_pool = BrowserPageTransport(pages=settings.monitor_browser_pages,
            timeout=settings.monitor_browser_timeout, channel=settings.monitor_browser_channel,
            access_state=access_state)
    elif settings.monitor_identity_enabled:
        from xhs_platform.monitoring.identities import IdentityPool
        identity_pool = IdentityPool(
            settings.monitor_identity_store, size=settings.monitor_identity_count,
            refresh_seconds=settings.monitor_identity_refresh_seconds,
            proxies=proxies,
            proxy=settings.monitor_http_proxy.get_secret_value() if settings.monitor_http_proxy else None,
            timeout=settings.monitor_browser_timeout, channel=settings.monitor_browser_channel,
            proxy_cooldown_seconds=settings.monitor_proxy_cooldown_seconds,
            proxy_block_threshold=settings.monitor_proxy_block_threshold,
            init_via_proxy=settings.monitor_identity_init_via_proxy,
        )
    async def execute():
        try:
            return await serve(
                engine, data_root=args.data_root or settings.monitor_data_root,
                max_inflight=args.max_inflight if args.max_inflight is not None else settings.monitor_concurrency,
                hourly_limit=args.hourly_limit if args.hourly_limit is not None else settings.monitor_hourly_limit,
                round_limit=args.round_limit if args.round_limit is not None else settings.monitor_round_limit,
                jitter=settings.monitor_jitter_range, once=args.once, identity_pool=identity_pool,
                daily_limit=settings.monitor_daily_limit, access_state=access_state,
                drain_timeout=settings.monitor_drain_timeout,
                plan_in_worker=settings.monitor_plan_in_worker, keep_alive_paused=settings.monitor_keep_alive_paused,
                task_id=args.task_id,
            )
        finally:
            if identity_pool:
                await identity_pool.aclose()
    try:
        from xhs_platform.monitoring.readiness import verify_database
        verify_database(engine, settings.expected_database)
        asyncio.run(execute())
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
