"""Overview reads only existing facts. Missing schedule markers remain NULL."""

from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from xhs_platform.db.task_schema import tasks, shards
from xhs_platform.monitoring.runs import TASK_TYPES
from xhs_platform.monitoring.targets import TABLES
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.web_query.monitor_list import monitor_list
from xhs_platform.web_query.monitor_models import MonitorQuery


def overview(conn):
    now = conn.scalar(select(func.clock_timestamp()))
    day = now.astimezone(ZoneInfo("Asia/Shanghai")).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    stats, runs = {}, {}
    count24 = 0
    for kind, table in TABLES.items():
        counts = {
            status: amount
            for status, amount in conn.execute(
                select(table.c.status, func.count())
                .where(table.c.status != "removed")
                .group_by(table.c.status)
            )
        }
        stats[kind] = {
            "total": str(sum(counts.values())),
            **{s: str(counts.get(s, 0)) for s in ("active", "paused", "unavailable")},
            "failed": str(
                conn.scalar(
                    select(func.count())
                    .select_from(table)
                    .where(table.c.status != "removed", table.c.last_failure_code.is_not(None))
                )
            ),
            "last_success_at": conn.scalar(
                select(func.max(table.c.last_success_at)).where(table.c.status != "removed")
            ),
        }
        obs = OBS[kind]
        count24 += conn.scalar(
            select(func.count())
            .select_from(obs)
            .where(
                obs.c.observed_at >= now - timedelta(hours=24),
                obs.c.observed_at <= now,
                obs.c.fetch_status.in_(("success", "partial_success")),
                obs.c.sales_value.is_not(None),
            )
        )
        task = (
            conn.execute(
                select(tasks)
                .where(tasks.c.task_type == TASK_TYPES[kind])
                .order_by(tasks.c.created_at.desc(), tasks.c.id.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        runs[kind] = None
        if task:
            totals = conn.execute(
                select(
                    func.coalesce(func.sum(shards.c.success_count), 0),
                    func.coalesce(func.sum(shards.c.failure_count), 0),
                ).where(shards.c.task_id == task["id"])
            ).one()
            error = conn.execute(
                select(shards.c.last_error)
                .where(shards.c.task_id == task["id"], shards.c.last_error != {})
                .order_by(shards.c.updated_at.desc())
                .limit(1)
            ).scalar()
            request = task["request_json"]
            runs[kind] = {
                "task_id": str(task["id"]),
                "status": task["status"],
                "scheduled_slot": request.get("slot"),
                "created_at": task["created_at"],
                "started_at": task["started_at"],
                "finished_at": task["finished_at"],
                "success_count": str(totals[0]),
                "failure_count": str(totals[1]),
                "total_shards": task["total_shards"],
                "completed_shards": task["completed_shards"],
                "failed_shards": task["failed_shards"],
                "missed": request.get("missed")
                if isinstance(request.get("missed"), bool)
                else None,
                "catch_up": request.get("catch_up")
                if isinstance(request.get("catch_up"), bool)
                else None,
                "error_message": (error or {}).get("message"),
            }
    daily = dict(
        conn.execute(
            select(tasks.c.status, func.count())
            .where(
                tasks.c.task_type.in_(TASK_TYPES.values()),
                tasks.c.finished_at >= day,
                tasks.c.finished_at <= now,
            )
            .group_by(tasks.c.status)
        ).all()
    )
    rankings = {
        "goods-growth": monitor_list(conn, "goods", MonitorQuery(view="growth", limit=20))["items"],
        "shop-growth": monitor_list(conn, "shop", MonitorQuery(view="growth", limit=20))["items"],
        "low-fan-high-sales": monitor_list(conn, "goods", MonitorQuery(view="low-fan", limit=20))[
            "items"
        ],
    }
    return {
        "goods": stats["goods"],
        "shops": stats["shop"],
        "successful_observations_24h": str(count24),
        "completed_tasks_today": str(daily.get("completed", 0)),
        "failed_tasks_today": str(daily.get("failed", 0)),
        "partial_tasks_today": str(daily.get("partial_completed", 0)),
        "goods_growth_max": rankings["goods-growth"][0]["estimated_24h_growth"]
        if rankings["goods-growth"]
        else None,
        "shop_growth_max": rankings["shop-growth"][0]["estimated_24h_growth"]
        if rankings["shop-growth"]
        else None,
        "rankings": rankings,
        "latest_runs": runs,
        "queried_at": now,
    }
