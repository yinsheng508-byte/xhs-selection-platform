"""One quality dictionary over the existing, precision-safe business projection."""
from sqlalchemy import case, func, select

from xhs_platform.web_query.monitor_list import monitor_base
from .versions import active_version


def metric_quality(conn, kind):
    base = monitor_base(kind)
    reason = case(
        (base.c.current_observation_id.is_(None), "NO_VALID_SAMPLE"),
        (base.c.estimated_24h_growth.is_not(None), "CALCULATED"),
        else_=base.c.ineligible_reason,
    )
    counts = dict(conn.execute(select(reason, func.count()).select_from(base)
        .where(base.c.monitor_status != "removed").group_by(reason)).all())
    return {"kind": kind, "calculation_version": active_version(),
        "scope": "monitor_targets_except_removed", "total": sum(counts.values()),
        "reasons": counts}
