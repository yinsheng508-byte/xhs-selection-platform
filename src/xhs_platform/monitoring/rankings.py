"""Three live rankings backed by the latest successful observation pair."""

import base64
import binascii
import json
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, or_, select, true

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import goods, shops
from xhs_platform.monitoring.schema import (
    goods_monitor_observations,
    goods_monitor_targets,
    growth_metrics,
    shop_monitor_observations,
    shop_monitor_targets,
)
from xhs_platform.monitoring.versions import active_version

LOW_FAN_LIMIT = 1000

KINDS = {"goods-growth": "goods", "shop-growth": "shop", "low-fan-high-sales": "goods"}


def _decode(value, ranking):
    if not value:
        return None
    try:
        raw = json.loads(base64.urlsafe_b64decode(value.encode()))
        if raw["ranking"] != ranking or not isinstance(raw["platform_id"], str):
            raise ValueError
        return Decimal(raw["growth"]), int(raw["sales"]), raw["platform_id"]
    except (KeyError, ValueError, InvalidOperation, TypeError, binascii.Error):
        raise CoreError("INVALID_CURSOR", "validation") from None


def _encode(ranking, row):
    raw = {
        "ranking": ranking,
        "growth": str(row["estimated_24h_growth"]),
        "sales": row["current_value"],
        "platform_id": row["platform_id"],
    }
    return base64.urlsafe_b64encode(json.dumps(raw, separators=(",", ":")).encode()).decode()


def ranking_select(name):
    """Authoritative eligibility and projection shared by read-only Web views."""
    if name not in KINDS:
        raise CoreError("INVALID_PAYLOAD", "validation")
    kind = KINDS[name]
    low_fan = name == "low-fan-high-sales"
    if active_version().startswith('monitor-growth-v3'):
        from xhs_platform.web_query.monitor_list import monitor_base
        from sqlalchemy import BigInteger,DateTime,cast
        b=monitor_base(kind)
        latest=select(b,b.c.current_sales.label('current_value'),
            cast(b.c.metric_context['metric_id'].astext,BigInteger).label('metric_id'),
            cast(b.c.metric_context['calculated_at'].astext,DateTime(timezone=True)).label('calculated_at'),
            b.c.current_price.label('price'),b.c.current_fans.label('fans'),b.c.sales_text.label('current_sales_text')).where(
                b.c.monitor_status=='active',b.c.metric_context['current_qualified'].astext=='true',
                b.c.estimated_24h_growth.is_not(None))
        if low_fan:latest=latest.where(b.c.estimated_24h_growth>0,b.c.current_sales>=100,
            b.c.current_fans<LOW_FAN_LIMIT,b.c.metric_context['fans_qualified'].astext=='true')
        latest=latest.subquery('eligible_latest_metric')
        return select(latest),latest
    obs = goods_monitor_observations if kind == "goods" else shop_monitor_observations
    target = goods_monitor_targets if kind == "goods" else shop_monitor_targets
    key = "goods_id" if kind == "goods" else "seller_id"
    newest = (
        select(obs.c.id)
        .where(
            obs.c[key] == target.c[key],
            obs.c.fetch_status.in_(("success", "partial_success")),
            obs.c.sales_value.is_not(None),
            obs.c.origin == "native_monitor",
        )
        .order_by(obs.c.producer_observed_at.desc(), obs.c.id.desc())
        .limit(1)
        .correlate(target)
        .scalar_subquery()
    )
    # Resolve each active object's anchor once. Historical eligible metrics can
    # outnumber targets by years, so never start a ranking by scanning those rows.
    anchors = (
        select(target.c[key].label("platform_id"), newest.label("observation_id"))
        .where(target.c.status == "active")
        .cte("latest_native")
        .prefix_with("MATERIALIZED")
    )
    metric = (
        select(growth_metrics)
        .where(
            growth_metrics.c.target_type == kind,
            growth_metrics.c.target_platform_id == anchors.c.platform_id,
            growth_metrics.c.current_observation_id == anchors.c.observation_id,
            growth_metrics.c.calculation_version == active_version(),
            growth_metrics.c.rank_eligible.is_(True),
        )
        .limit(1)
        .correlate(anchors)
        .lateral("current_metric")
    )
    latest = (
        select(metric, anchors.c.platform_id)
        .select_from(anchors.join(metric, true()))
        .subquery("eligible_latest_metric")
    )
    current = obs.alias("current_observation")
    previous = obs.alias("previous_observation")
    entity = goods if kind == "goods" else shops
    entity_columns = (
        [
            goods.c.title.label("name"),
            goods.c.goods_url.label("url"),
            goods.c.current_price.label("price"),
            goods.c.seller_id.label("seller_id"),
            shops.c.current_fans.label("fans"),
            shops.c.fans_source,
            shops.c.fans_observed_at,
        ]
        if kind == "goods"
        else [
            shops.c.name.label("name"),
            shops.c.shop_url.label("url"),
            shops.c.current_fans.label("fans"),
            shops.c.fans_source,
            shops.c.fans_observed_at,
        ]
    )
    query = (
        select(
            latest.c.id.label("metric_id"),
            latest.c.platform_id,
            latest.c.previous_observation_id,
            latest.c.current_observation_id,
            latest.c.previous_value,
            latest.c.current_value,
            latest.c.delta_value,
            latest.c.interval_hours,
            latest.c.estimated_24h_growth,
            latest.c.input_precision,
            latest.c.calculated_at,
            current.c.producer_observed_at.label("current_observed_at"),
            previous.c.producer_observed_at.label("previous_observed_at"),
            current.c.sales_text.label("current_sales_text"),
            previous.c.sales_text.label("previous_sales_text"),
            target.c.status.label("monitor_status"),
            *entity_columns,
        )
        .select_from(latest)
        .join(target, and_(target.c[key] == latest.c.platform_id, target.c.status == "active"))
        .join(current, current.c.id == latest.c.current_observation_id)
        .join(previous, previous.c.id == latest.c.previous_observation_id)
        .join(entity, entity.c[key] == latest.c.platform_id)
    )
    if kind == "goods":
        query = query.outerjoin(shops, shops.c.seller_id == goods.c.seller_id)
    if low_fan:
        query = query.where(
            shops.c.current_fans < LOW_FAN_LIMIT,
            shops.c.current_fans.is_not(None),
            shops.c.fans_source.is_not(None),
            current.c.sales_value >= 100,
        )
    return query, latest


def ranking(conn, name, *, limit=50, after=None):
    if not 1 <= limit <= 100:
        raise CoreError("INVALID_PAYLOAD", "validation")
    query, latest = ranking_select(name)
    low_fan = name == "low-fan-high-sales"
    cursor = _decode(after, name)
    if cursor:
        growth, sales, platform_id = cursor
        smaller = latest.c.estimated_24h_growth < growth
        same_growth = latest.c.estimated_24h_growth == growth
        if low_fan:
            query = query.where(
                or_(
                    smaller,
                    and_(same_growth, latest.c.current_value < sales),
                    and_(
                        same_growth,
                        latest.c.current_value == sales,
                        latest.c.platform_id > platform_id,
                    ),
                )
            )
        else:
            query = query.where(or_(smaller, and_(same_growth, latest.c.platform_id > platform_id)))
    ordering = [latest.c.estimated_24h_growth.desc()]
    if low_fan:
        ordering.append(latest.c.current_value.desc())
    ordering.append(latest.c.platform_id.asc())
    rows = [
        dict(row) for row in conn.execute(query.order_by(*ordering).limit(limit + 1)).mappings()
    ]
    next_cursor = _encode(name, rows[limit - 1]) if len(rows) > limit else None
    return {"ranking": name, "items": rows[:limit], "next_cursor": next_cursor}
