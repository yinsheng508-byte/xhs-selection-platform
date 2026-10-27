"""Bounded detail/source/observation reads for an existing monitor identity."""

import base64
import binascii
import json
from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import func, literal, select

from xhs_platform.catalog.links import monitor_links, project_links
from xhs_platform.categories.schema import goods_categories
from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import goods, keywords, source_hits
from xhs_platform.monitoring.schema import goods_monitor_targets
from xhs_platform.monitoring.targets import KEYS, TABLES
from xhs_platform.monitoring.versions import active_version
from xhs_platform.web_query.monitor_list import monitor_base
from xhs_platform.web_query.pagination import decimal_row, paged
from xhs_platform.web_query.trend import point_select
from xhs_platform.workbench.visibility import context, target_connection, visible_base


def require_target(conn, kind, platform_id):
    if context(conn):
        target_connection(conn, kind, platform_id)
        return
    if conn.info.get("include_collected"):
        table = monitor_base(kind, True, conn.info.get("catalog_category_id"))
        exists = conn.scalar(select(table.c.id).where(table.c.platform_id == platform_id))
    else:
        table = TABLES[kind]
        exists = conn.scalar(select(table.c.id).where(table.c[KEYS[kind]] == platform_id))
    if exists is None:
        raise HTTPException(404, "Monitor target not found")


def detail(conn, kind, platform_id):
    base = visible_base(conn, kind, [platform_id])
    raw = conn.execute(select(base).where(base.c.platform_id == platform_id)).mappings().first()
    if raw is None:
        raise HTTPException(404, "Monitor target not found")
    item = decimal_row(raw)
    item["ineligible_reason"] = (
        None if item["estimated_24h_growth"] is not None else item["ineligible_reason"]
    )
    item["cover_url"] = (
        f"/api/v1/monitoring/goods/{quote(platform_id, safe='')}/cover"
        if kind == "goods" and item["image_status"] == "saved"
        else None
    )
    if conn.info.get('display_dataset'):
        if item.get('cover_url'):item['cover_url']+='?dataset_id='+str(conn.info['display_dataset']['id'])
    linked = None
    if kind == "goods" and item["seller_id"]:
        table = visible_base(conn, "shop", [item["seller_id"]])
        linked = (
            conn.scalar(
                select(table.c.id).where(
                    table.c.platform_id == item["seller_id"], table.c.monitor_status != "removed"
                )
            )
            is not None
        )
    from xhs_platform.display.service import metadata
    return {
        **metadata(conn),
        "item": monitor_links(kind, item),
        "linked_shop_monitored": linked,
        "queried_at": datetime.now(UTC),
    }


def observations(conn, kind, platform_id, query):
    require_target(conn, kind, platform_id)
    conn = target_connection(conn, kind, platform_id)
    from xhs_platform.monitoring.observations import TABLES as OBS
    from xhs_platform.monitoring.targets import KEYS
    obs=OBS[kind];version=active_version();inner=None
    cutoff=conn.scalar(select(func.max(obs.c.id)).where(obs.c[KEYS[kind]]==platform_id)) or 0
    if query.cursor:
        try:
            raw=json.loads(base64.b64decode(query.cursor,altchars=b'-_',validate=True))
            if raw['v']!=2 or type(raw['cutoff']) is not int or raw['cutoff']<0:raise ValueError
            if raw['version']!=version:raise CoreError('TREND_VERSION_CHANGED','validation',message='指标版本已更新，请重新打开更新记录')
            cutoff=raw['cutoff'];inner=raw['cursor']
            if not isinstance(inner,str):raise ValueError
        except (ValueError,TypeError,KeyError,binascii.Error,UnicodeError):
            raise CoreError('INVALID_CURSOR','validation') from None
    table = point_select(kind, platform_id).where(obs.c.id<=cutoff).subquery("observations")
    page=paged(conn,select(table),[(table.c.observed_at, False), (table.c.id, False)],
        query.model_copy(update={'cursor':inner}),f"{kind}:{platform_id}:observations:{version}:{cutoff}")
    for key in ('next_cursor','prev_cursor'):
        if page[key]:page[key]=base64.urlsafe_b64encode(json.dumps({'v':2,'cutoff':cutoff,'version':version,'cursor':page[key]}).encode()).decode()
    page.update(dataset_id=None,stage='audit',data_cutoff=None,published_at=None,state_as_of=datetime.now(UTC))
    return page


def sources(conn, kind, platform_id, query):
    require_target(conn, kind, platform_id)
    personal = context(conn) is not None and context(conn)["account"]["role"] != "operator"
    conn = target_connection(conn, kind, platform_id)
    table = (
        select(
            source_hits.c.id,
            source_hits.c.source_type,
            source_hits.c.source_ref,
            source_hits.c.keyword_id,
            keywords.c.text.label("keyword"),
            source_hits.c.task_id,
            source_hits.c.sort_type,
            source_hits.c.hit_at,
        )
        .outerjoin(keywords, keywords.c.id == source_hits.c.keyword_id)
        .where(
            source_hits.c.entity_type == kind,
            source_hits.c.entity_platform_id == platform_id,
            literal(False) if personal else literal(True),
        )
        .subquery("sources")
    )
    result=paged(conn,select(table),[(table.c.hit_at,False),(table.c.id,False)],query,f'{kind}:{platform_id}:sources')
    result.update(dataset_id=None,stage='audit',data_cutoff=None,published_at=None,state_as_of=datetime.now(UTC),source_access='restricted' if personal else 'allowed')
    return result


def related_goods(conn, seller_id, query):
    require_target(conn, "shop", seller_id)
    if context(conn):
        visible = visible_base(conn, "goods")
        table = (
            select(
                visible.c.id,
                visible.c.platform_id.label("goods_id"),
                visible.c.name.label("title"),
                visible.c.url.label("goods_url"),
                visible.c.current_price,
                visible.c.current_sales,
                visible.c.sales_precision,
                visible.c.estimated_24h_growth,
                visible.c.growth_observed_at,
                visible.c.growth_is_fallback,
                visible.c.input_precision,
                visible.c.catalog_seen_at.label("last_seen_at"),
                visible.c.monitor_status,
            )
            .where(visible.c.seller_id == seller_id)
            .subquery("related_goods")
        )
        selection = select(table)
    else:
        monitored = monitor_base("goods")
        table = (
            select(
                goods.c.id,
                goods.c.goods_id,
                goods.c.title,
                goods.c.goods_url,
                goods.c.current_price,
                goods.c.current_sales,
                goods.c.sales_precision,
                monitored.c.estimated_24h_growth,
                monitored.c.growth_observed_at,
                monitored.c.growth_is_fallback,
                monitored.c.input_precision,
                goods.c.last_seen_at,
                goods_monitor_targets.c.status.label("monitor_status"),
            )
            .outerjoin(goods_monitor_targets, goods_monitor_targets.c.goods_id == goods.c.goods_id)
            .outerjoin(monitored, monitored.c.platform_id == goods.c.goods_id)
            .where(goods.c.seller_id == seller_id, goods.c.deleted_at.is_(None))
            .subquery("related_goods")
        )
        selection = select(table)
        if conn.info.get("catalog_category_id"):
            selection = selection.where(
                table.c.goods_id.in_(
                    select(goods_categories.c.goods_id).where(
                        goods_categories.c.category_id == conn.info["catalog_category_id"]
                    )
                )
            )
    columns = (
        [(table.c.last_seen_at, False), (table.c.goods_id, True)]
        if context(conn)
        else [(table.c.last_seen_at, False), (table.c.id, False)]
    )
    if getattr(query, "sort_by", "last_seen_at") == "estimated_daily_revenue":
        revenue = (table.c.estimated_24h_growth * table.c.current_price).label("estimated_daily_revenue")
        selection = selection.add_columns(revenue)
        columns = [(revenue, query.sort_direction == "asc"), (table.c.goods_id, True)]
    elif getattr(query, "sort_by", "last_seen_at") == "estimated_24h_growth":
        columns = [
            (table.c.estimated_24h_growth, query.sort_direction == "asc"),
            (table.c.goods_id, True),
        ]
    elif getattr(query, "sort_direction", "desc") == "asc":
        columns[0] = (table.c.last_seen_at, True)
    result = paged(
        conn,
        selection,
        columns,
        query,
        f"shop:{seller_id}:related-goods",
    )

    result["items"] = [
        project_links("goods", row | {"seller_id": seller_id}) for row in result["items"]
    ]
    return result
