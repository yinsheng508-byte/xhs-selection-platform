"""Read-only operational counters, separate from business growth metrics."""

import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Integer, cast, create_engine, func, select, text

from xhs_platform.core.config import load_settings
from xhs_platform.db.task_schema import shards, tasks
from xhs_platform.monitoring.runs import latest_slot
from xhs_platform.monitoring.schema import (
    goods_images,
    goods_monitor_observations,
    goods_monitor_targets,
    monitor_access_budget,
    shop_monitor_observations,
    shop_monitor_targets,
)


def collect_status(engine, *, access_state=None, identities=None, include_business=False):
    with engine.connect().execution_options(isolation_level='REPEATABLE READ') as c, c.begin():
        c.execute(text("SET TRANSACTION READ ONLY"))
        now = c.scalar(select(func.clock_timestamp()))
        slot = latest_slot(now)
        result = {
            "at": now.isoformat(),
            "slot": slot.isoformat(),
            "targets": {},
            "requests": {},
            "observations": {},
            "queue": {},
            "alerts": [],
        }
        for kind, target, obs in [
            ("goods", goods_monitor_targets, goods_monitor_observations),
            ("shop", shop_monitor_targets, shop_monitor_observations),
        ]:
            counts = dict(
                c.execute(select(target.c.status, func.count()).group_by(target.c.status)).all()
            )
            successful_in_slot = select(obs.c.id).where(
                obs.c[{"goods": "goods_id", "shop": "seller_id"}[kind]] ==
                target.c[{"goods": "goods_id", "shop": "seller_id"}[kind]],
                obs.c.producer_observed_at >= slot, obs.c.producer_observed_at <= now,
                obs.c.fetch_status.in_(("success", "partial_success")),
                obs.c.sales_value.is_not(None),
                *([obs.c.origin == "native_monitor"] if "origin" in obs.c else []),
            ).exists()
            covered = c.scalar(
                select(func.count())
                .select_from(target)
                .where(target.c.status == "active", successful_in_slot)
            )
            result["targets"][kind] = {
                "states": counts,
                "covered_this_slot": covered,
                "active": counts.get("active", 0),
            }
            maximum = c.scalar(select(func.max(obs.c.id))) or 0
            # Bounded operational sample; full coverage comes from target state above.
            recent = (obs.c.id > max(0, maximum - 10000)) & (obs.c.origin == "native_monitor")
            minute = c.scalar(
                select(func.count())
                .select_from(obs)
                .where(recent, obs.c.observed_at >= now - timedelta(minutes=1))
            )
            successful = c.scalar(
                select(func.count())
                .select_from(obs)
                .where(
                    recent,
                    obs.c.observed_at >= now - timedelta(minutes=1),
                    obs.c.fetch_status.in_(("success", "partial_success")),
                    obs.c.sales_value.is_not(None),
                )
            )
            failures = dict(
                c.execute(
                    select(obs.c.error_code, func.count())
                    .where(
                        recent,
                        obs.c.observed_at >= now - timedelta(minutes=1),
                        obs.c.error_code.is_not(None),
                    )
                    .group_by(obs.c.error_code)
                ).all()
            )
            distinct_successful = c.scalar(select(func.count(func.distinct(
                obs.c[{"goods": "goods_id", "shop": "seller_id"}[kind]]))).where(
                    recent, obs.c.producer_observed_at >= now - timedelta(minutes=1),
                    obs.c.producer_observed_at <= now,
                    obs.c.fetch_status.in_(("success", "partial_success")),
                    obs.c.sales_value.is_not(None)))
            result["observations"][kind] = {
                "last_minute": minute,
                "successful_last_minute": successful,
                "success_rate": round(successful / minute, 4) if minute else None,
                "distinct_successful_last_minute": distinct_successful,
                "successful_per_second": round(distinct_successful / 60, 4),
                "errors_last_minute": failures,
                "sample_max_ids": 10000,
                "window_may_be_truncated": maximum >= 10000
                and bool(
                    c.scalar(select(func.min(obs.c.observed_at)).where(recent))
                    >= now - timedelta(minutes=1)
                )
                if minute
                else False,
            }
        query = (
            select(
                shards.c.status,
                func.count(),
                func.sum(
                    func.greatest(
                        cast(shards.c.payload_json["target"].astext, Integer)
                        - shards.c.success_count
                        - shards.c.skip_count,
                        0,
                    )
                ),
            )
            .join(tasks, shards.c.task_id == tasks.c.id)
            .where(tasks.c.task_type.in_(("monitor_goods_run", "monitor_shops_run")))
            .group_by(shards.c.status)
        )
        for state, count, remaining in c.execute(query):
            result["queue"][state] = {"shards": count, "remaining_targets": int(remaining or 0)}
        result["requests"]["reserved_last_24h"] = int(
            c.scalar(
                select(func.coalesce(func.sum(monitor_access_budget.c.requests_used), 0)).where(
                    monitor_access_budget.c.window_start >= now - timedelta(hours=24)
                )
            )
            or 0
        )
        result["covers"] = dict(
            c.execute(
                select(goods_images.c.download_status, func.count()).group_by(
                    goods_images.c.download_status
                )
            ).all()
        )
        result["runs"] = []
        for run in c.execute(select(tasks.c.id, tasks.c.status,
            tasks.c.request_json["kind"].astext.label("kind"),
            tasks.c.request_json["slot"].astext.label("slot"),
            tasks.c.request_json["purpose"].astext.label("purpose"),
            func.jsonb_array_length(tasks.c.request_json["target_ids"]).label("planned"),
            ).where(tasks.c.task_type.in_(
                ("monitor_goods_run", "monitor_shops_run")))
            .order_by(tasks.c.created_at.desc(), tasks.c.id.desc()).limit(20)).mappings():
            result["runs"].append({"task_id": str(run["id"]), "kind": run["kind"],
                "status": run["status"], "slot": run["slot"],
                "purpose": run["purpose"] or ("daily" if run["slot"] else "manual"),
                "planned": run["planned"] or 0})
        from xhs_platform.workbench.operations import snapshot
        if include_business:result['business']=json.loads(json.dumps(snapshot(c),default=str))
        if result["queue"].get("paused", {}).get("shards", 0):
            result["alerts"].append("MONITOR_SHARDS_PAUSED")
        if result["queue"].get("failed", {}).get("shards", 0):
            result["alerts"].append("MONITOR_SHARDS_FAILED")
        for kind in result["observations"]:
            errors = result["observations"][kind]["errors_last_minute"]
            if sum(errors.get(code, 0) for code in ("RATE_LIMITED", "MONITOR_ACCESS_BLOCKED")) >= 3:
                result["alerts"].append("MONITOR_ACCESS_FAILURE_THRESHOLD")
    if access_state:
        outcome = access_state.outcome()
        result["access"] = outcome or {"status": "ready"}
        if outcome:
            result["alerts"].append(outcome["error_code"])
    if identities is not None:
        result["sessions"] = identities
        # Expired anonymous sessions refresh lazily on the next real task.
        # Only a fully blocked pool is unavailable without operator action.
        if identities.get("identities") and identities.get("blocked") == identities["identities"]:
            result["alerts"].append("MONITOR_NO_ACTIVE_SESSION")
    return result


def write_status(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump({"source_revision":os.environ.get("XHS_RELEASE_SHA","unknown"),**value}, out, ensure_ascii=False, default=str)
    os.replace(temporary, path)


def main():
    from xhs_platform.monitoring.access_state import AccessState

    settings = load_settings()
    os.environ["XHS_MONITOR_SCHEDULE_HOUR"] = str(settings.monitor_schedule_hour)
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        with engine.connect() as c:
            if c.scalar(text("select current_database()")) != settings.expected_database:
                raise ValueError("Monitoring database identity mismatch")
        print(
            json.dumps(
                collect_status(engine, access_state=AccessState(settings.monitor_access_state)),
                default=str,
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
