"""Student-safe, read-only dashboard derived from actual observations."""

from datetime import timedelta

from sqlalchemy import and_, func, select

from xhs_platform.web_query.monitor_list import monitor_list
from xhs_platform.web_query.monitor_models import MonitorQuery

from .distributions import goods_distributions
from .visibility import personal_summary, visible_base


def overview(conn):
    at = conn.scalar(select(func.clock_timestamp()))
    summary = {}
    for kind in ("goods", "shop"):
        b = visible_base(conn, kind)
        valid = (
            b.c.monitor_status.in_(("active", "collected"))
            if conn.info.get("include_collected")
            else b.c.monitor_status == "active"
        )
        updated_at = b.c.last_success_at if conn.info.get("include_collected") else b.c.current_observed_at
        total, updated, comparable = conn.execute(select(
            func.count(),
            func.count().filter(and_(updated_at >= at - timedelta(hours=24), updated_at <= at)),
            func.count().filter(b.c.estimated_24h_growth.is_not(None)),
        ).select_from(b).where(valid)).one()
        summary[kind] = {"active": total, "updated_24h": updated, "comparable": comparable}
    boards = {
        name: monitor_list(conn, kind, MonitorQuery(view=view, limit=20), summary_only=True)["items"]
        for name, kind, view in [
            ("goods-growth", "goods", "growth"),
            ("shop-growth", "shop", "growth"),
            ("goods-low-fan", "goods", "low-fan"),
            ("shop-low-fan", "shop", "low-fan"),
        ]
    }
    return {
        "personal": personal_summary(conn),
        "summary": summary,
        # Retired charts retain empty fields for already-open older clients.
        "series": {"goods": [], "shop": []},
        "categories": [],
        "distributions": goods_distributions(conn),
        "rankings": boards,
        "queried_at": at,
    }
