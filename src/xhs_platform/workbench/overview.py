"""Student-safe, read-only dashboard derived from actual observations."""

from datetime import timedelta

from sqlalchemy import and_, func, select

from xhs_platform.web_query.monitor_list import monitor_list
from xhs_platform.web_query.monitor_models import MonitorQuery

from .distributions import goods_distributions
from .visibility import personal_summary, visible_base


def overview(conn):
    edition=conn.info.get('display_dataset')
    if edition and edition['report'].get('overview'):
        from xhs_platform.display.service import metadata,scope_changed
        if not scope_changed(conn,edition):
            import copy
            from .visibility import memberships,context
            from .schema import favorites
            cached=copy.deepcopy(edition['report']['overview']);ctx=context(conn)
            for name,rows in cached['rankings'].items():
                kind='goods' if name.startswith('goods') else 'shop'
                own=memberships(conn,kind)
                saved=set(conn.scalars(select(favorites.c.platform_id).where(favorites.c.account_id==ctx['account']['id'],favorites.c.target_type==kind))) if ctx else set()
                for row in rows:row.update(is_mine=row['platform_id'] in own,is_favorite=row['platform_id'] in saved)
            return {**cached,**metadata(conn),'personal':personal_summary(conn),'queried_at':conn.scalar(select(func.clock_timestamp()))}
    at = edition['cutoff'] if edition else conn.scalar(select(func.clock_timestamp()))
    from xhs_platform.monitoring.versions import active_version
    v3=((edition or {}).get('calculation_version') or active_version()).startswith('monitor-growth-v3')
    summary = {}
    for kind in ("goods", "shop"):
        b = visible_base(conn, kind)
        valid = (
            b.c.monitor_status.in_(("active", "collected"))
            if conn.info.get("include_collected")
            else b.c.monitor_status == "active"
        )
        # The published catalog retains paused/unavailable objects. Its total
        # must match All data; active is retained as the legacy subset field.
        updated_at=b.c.current_observed_at
        comparable_rule=and_(b.c.estimated_24h_growth.is_not(None),b.c.monitor_status=='active')
        if v3:comparable_rule=and_(comparable_rule,b.c.metric_context['current_qualified'].astext=='true')
        total,active,updated,comparable=conn.execute(select(
            func.count(),func.count().filter(valid),
            func.count().filter(and_(updated_at>=at-timedelta(hours=24),updated_at<=at)),
            func.count().filter(comparable_rule),
        ).select_from(b).where(b.c.monitor_status!='removed')).one()
        summary[kind]={'total':total,'active':active,'updated_24h':updated,'comparable':comparable}
    boards = {
        name: monitor_list(conn, kind, MonitorQuery(view=view, limit=20), summary_only=True)["items"]
        for name, kind, view in [
            ("goods-growth", "goods", "growth"),
            ("shop-growth", "shop", "growth"),
            ("goods-low-fan", "goods", "low-fan"),
            ("shop-low-fan", "shop", "low-fan"),
        ]
    }
    from xhs_platform.web_query.monitor_models import MonitorItem
    boards={key:[MonitorItem.model_validate(item).model_dump() for item in rows] for key,rows in boards.items()}
    from xhs_platform.display.service import metadata
    return {
        **metadata(conn),
        "personal": personal_summary(conn),
        "summary": summary,
        # Retired charts retain empty fields for already-open older clients.
        "series": {"goods": [], "shop": []},
        "categories": [],
        "distributions": goods_distributions(conn),
        "rankings": boards,
        "queried_at": at,
    }
