"""Official monitor membership, current facts and M05-authorized rank views."""

from datetime import timedelta
from urllib.parse import quote

from sqlalchemy import Numeric, and_, case, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import distinct_on

from xhs_platform.catalog.links import monitor_links
from xhs_platform.categories.schema import goods_categories, product_categories
from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import goods, shops
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.rankings import LOW_FAN_LIMIT, ranking_select
from xhs_platform.monitoring.schema import goods_images, growth_metrics
from xhs_platform.monitoring.targets import KEYS, TABLES
from xhs_platform.monitoring.versions import active_version
from xhs_platform.web_query.pagination import decimal_row, paged


def monitor_base(kind, include_collected=False, category_scope=None):
    target, key, obs = TABLES[kind], KEYS[kind], OBS[kind]
    entity = goods if kind == "goods" else shops
    success = (
        select(
            obs,
            literal(1).label("position"),
        )
        .where(
            obs.c.fetch_status.in_(("success", "partial_success")),
            obs.c.sales_value.is_not(None),
            obs.c.origin == "native_monitor",
        )
        .where(obs.c[key] == target.c[key])
        .order_by(obs.c.producer_observed_at.desc(), obs.c.id.desc())
        .limit(1)
        .correlate(target)
        .lateral("successful")
    )
    latest = (
        select(
            obs.c[key],
            obs.c.observed_at,
            obs.c.fetch_status,
            literal(1).label("position"),
        )
        .where(obs.c.origin == "native_monitor")
        .where(obs.c[key] == target.c[key])
        .order_by(obs.c.producer_observed_at.desc(), obs.c.id.desc())
        .limit(1)
        .correlate(target)
        .lateral("latest")
    )
    previous = obs.alias("previous")
    displayed_growth = growth_metrics.c.estimated_24h_growth
    displayed_precision = growth_metrics.c.input_precision
    growth_at = case((displayed_growth.is_not(None), success.c.producer_observed_at))
    fallback = literal(False)
    approximate_unchanged = literal(False)
    yesterday = None
    if kind == "goods" and not active_version().startswith('monitor-growth-v3'):
        # This is a display fallback, never a replacement observation or calculation.
        # Freeze calendar boundaries in the transaction and use Shanghai, not server TZ.
        today = func.date_trunc("day", func.timezone("Asia/Shanghai", func.now())).op("AT TIME ZONE")("Asia/Shanghai")
        day_sample = obs.alias("yesterday_sample")
        day_metric = growth_metrics.alias("yesterday_metric")
        yesterday = (
            select(day_metric.c.target_platform_id, day_metric.c.estimated_24h_growth,
                   day_metric.c.input_precision, day_sample.c.producer_observed_at)
            .join(day_sample, day_sample.c.id == day_metric.c.current_observation_id)
            .where(day_metric.c.target_type == "goods",
                   day_metric.c.calculation_version == active_version(),
                   day_metric.c.rank_eligible,
                   day_metric.c.estimated_24h_growth >= 0,
                   day_sample.c.goods_id == day_metric.c.target_platform_id,
                   day_sample.c.producer_observed_at >= today - timedelta(days=1),
                   day_sample.c.producer_observed_at < today)
            .ext(distinct_on(day_metric.c.target_platform_id))
            .order_by(day_metric.c.target_platform_id, day_sample.c.producer_observed_at.desc(), day_sample.c.id.desc())
            .subquery("yesterday_growth")
        )
        fallback = func.coalesce(and_(
            growth_metrics.c.ineligible_reason == "INTERVAL_TOO_SHORT",
            growth_metrics.c.estimated_24h_growth.is_(None),
            success.c.producer_observed_at >= today,
            success.c.producer_observed_at < today + timedelta(days=1),
            yesterday.c.estimated_24h_growth.is_not(None),
        ), False)
        displayed_growth = case((fallback, yesterday.c.estimated_24h_growth), else_=displayed_growth)
        displayed_precision = case((fallback, yesterday.c.input_precision), else_=displayed_precision)
        growth_at = case((fallback, yesterday.c.producer_observed_at), else_=growth_at)
        # An unchanged rounded display (e.g. 1万+) cannot establish zero growth.
        # Apply this after yesterday's fallback so every current-value reader agrees.
        approximate_unchanged = func.coalesce(and_(
            displayed_precision == "approximate", displayed_growth == 0,
        ), False)
        displayed_growth = case((approximate_unchanged, None), else_=displayed_growth)
        growth_at = case((approximate_unchanged, None), else_=growth_at)
        fallback = and_(fallback, ~approximate_unchanged)
    sales_value = (
        case((target.c.id.is_(None), entity.c.current_sales), else_=success.c.sales_value)
        if include_collected
        else success.c.sales_value
    )
    sales_precision = func.coalesce(
        case((target.c.id.is_(None), entity.c.sales_precision), else_=success.c.sales_precision)
        if include_collected
        else success.c.sales_precision,
        "missing",
    )
    ratio = cast(sales_value, Numeric) / func.nullif(shops.c.current_fans, 0)
    metric_context=func.coalesce(growth_metrics.c.policy_context,cast(literal('{}'),__import__('sqlalchemy').dialects.postgresql.JSONB))
    from xhs_platform.db.catalog_schema import operation_audits
    failed=select(operation_audits.c.id).where(operation_audits.c.operation_type=='monitor_growth_failed',
        operation_audits.c.target_ref==literal(kind+':')+cast(success.c.id,__import__('sqlalchemy').Text)+literal(':'+active_version())).exists()
    if active_version().startswith('monitor-growth-v3'):
        slot=func.date_trunc('day',func.timezone('Asia/Shanghai',func.now())).op('AT TIME ZONE')('Asia/Shanghai')
        current_qualified=func.coalesce(and_(success.c.producer_observed_at>=slot,
            success.c.producer_observed_at<=func.now(),success.c.producer_observed_at>=func.now()-timedelta(hours=36),
            sales_precision=='exact',metric_context['source_basis'].astext.is_not(None)),False)
        fans_known=func.coalesce(and_(shops.c.current_fans.is_not(None),shops.c.fans_observed_at.is_not(None),
            shops.c.fans_source.in_(('shop_ssr','goods_detail','http_structured')),
            shops.c.current_fields_meta['fans']['precision'].astext=='exact',
            shops.c.current_fields_meta['fans_conflict'].is_(None)),False)
        fans_fresh=and_(fans_known,shops.c.fans_observed_at<=func.now(),shops.c.fans_observed_at>=func.now()-timedelta(hours=36))
        ratio=case((fans_known,ratio),else_=None)
        metric_context=metric_context.op('||')(func.jsonb_build_object('current_qualified',current_qualified,
            'fans_qualified',fans_fresh,'fans_known',fans_known,'reference_slot',slot,
            'metric_id',cast(growth_metrics.c.id,__import__('sqlalchemy').Text),'calculated_at',growth_metrics.c.calculated_at,
            'metric_status',case((growth_metrics.c.id.is_not(None),growth_metrics.c.policy_context['metric_status'].astext),
                (failed,'failed'),(success.c.id.is_not(None),'pending'),else_='awaiting_sample')))
    fields = [
        (func.coalesce(target.c.id, entity.c.id) if include_collected else target.c.id).label("id"),
        entity.c.current_fields_meta,
        entity.c.last_seen_at.label("catalog_seen_at"),
        entity.c[key].label("platform_id"),
        (entity.c.title if kind == "goods" else entity.c.name).label("name"),
        (entity.c.goods_url if kind == "goods" else entity.c.shop_url).label("url"),
        (
            func.coalesce(target.c.status, "collected") if include_collected else target.c.status
        ).label("monitor_status"),
        (
            func.coalesce(target.c.add_source, "collected_catalog")
            if include_collected
            else target.c.add_source
        ).label("add_source"),
        target.c.add_reason,
        target.c.source_goods_id,
        target.c.source_keyword_id,
        target.c.source_task_id,
        (
            func.coalesce(target.c.created_at, entity.c.first_seen_at)
            if include_collected
            else target.c.created_at
        ).label("created_at"),
        or_(func.coalesce(target.c.baseline_ready, False), success.c.id.is_not(None)).label(
            "baseline_ready"
        ),
        (
            case((target.c.id.is_(None), entity.c.last_seen_at), else_=target.c.last_success_at)
            if include_collected
            else target.c.last_success_at
        ).label("last_success_at"),
        target.c.next_scheduled_slot,
        target.c.next_retry_at,
        target.c.last_failure_code,
        target.c.last_failure_message,
        success.c.id.label("current_observation_id"),
        success.c.producer_observed_at.label("current_observed_at"),
        latest.c.observed_at.label("latest_observed_at"),
        latest.c.fetch_status.label("latest_fetch_status"),
        sales_value.label("current_sales"),
        (
            case((target.c.id.is_(None), entity.c.sales_text), else_=success.c.sales_text)
            if include_collected
            else success.c.sales_text
        ).label("sales_text"),
        sales_precision.label("sales_precision"),
        growth_metrics.c.previous_observation_id,
        previous.c.producer_observed_at.label("previous_observed_at"),
        growth_metrics.c.previous_value,
        growth_metrics.c.delta_value,
        growth_metrics.c.interval_hours,
        displayed_growth.label("estimated_24h_growth"),
        displayed_precision.label("input_precision"),
        growth_at.label("growth_observed_at"),
        fallback.label("growth_is_fallback"),
        growth_metrics.c.calculation_version,
        metric_context.label('metric_context'),
        case((approximate_unchanged, "APPROXIMATE_UNCHANGED"), (fallback, None),
            (growth_metrics.c.id.is_not(None), growth_metrics.c.ineligible_reason), (failed,'CALCULATION_FAILED'),else_=(
            case((target.c.id.is_(None), "NOT_MONITORED"), (success.c.id.is_not(None), "CALCULATION_PENDING"), else_="BASELINE_ONLY")
            if include_collected
            else case((success.c.id.is_not(None), "CALCULATION_PENDING"), else_="BASELINE_ONLY")
        )).label("ineligible_reason"),
        shops.c.current_fans,
        ratio.label("sales_fans_ratio"),
        case(
            (ratio.is_(None), "missing"),
            (
                or_(
                    sales_precision == "approximate",
                    shops.c.current_fields_meta["fans"]["precision"].astext == "approximate",
                ),
                "approximate",
            ),
            else_="exact",
        ).label("sales_fans_ratio_precision"),
        shops.c.fans_source,
        shops.c.fans_observed_at,
    ]
    join = (
        (
            entity.outerjoin(target, entity.c[key] == target.c[key])
            if include_collected
            else target.join(entity, entity.c[key] == target.c[key])
        )
        .outerjoin(success, and_(success.c[key] == target.c[key], success.c.position == 1))
        .outerjoin(latest, and_(latest.c[key] == target.c[key], latest.c.position == 1))
        .outerjoin(
            growth_metrics,
            and_(
                growth_metrics.c.target_type == kind,
                growth_metrics.c.target_platform_id == target.c[key],
                growth_metrics.c.current_observation_id == success.c.id,
                growth_metrics.c.calculation_version == active_version(),
            ),
        )
        .outerjoin(previous, previous.c.id == growth_metrics.c.previous_observation_id)
    )
    if yesterday is not None:
        join = join.outerjoin(yesterday, yesterday.c.target_platform_id == target.c[key])
    if kind == "goods":
        # The seller's independent observations are never inferred from this product.
        seller_monitor = monitor_base("shop", include_collected, category_scope).alias(
            "seller_monitor"
        )
        join = join.outerjoin(
            seller_monitor,
            and_(
                seller_monitor.c.platform_id == goods.c.seller_id,
                seller_monitor.c.monitor_status != "removed",
            ),
        )
        fields += [
            seller_monitor.c.current_sales.label("shop_sales"),
            seller_monitor.c.sales_precision.label("shop_sales_precision"),
            seller_monitor.c.estimated_24h_growth.label("shop_growth"),
            seller_monitor.c.input_precision.label("shop_growth_precision"),
            seller_monitor.c.current_observed_at.label("shop_observed_at"),
        ]
        join = join.outerjoin(shops, shops.c.seller_id == goods.c.seller_id).outerjoin(
            goods_images,
            and_(
                goods_images.c.goods_id == goods.c.goods_id,
                goods_images.c.image_kind == "monitor_cover",
            ),
        )
        fields += [
            goods_categories.c.category_id,
            product_categories.c.name.label("category_name"),
            goods.c.seller_id,
            shops.c.name.label("shop_name"),
            shops.c.shop_url,
            goods.c.current_price,
            goods_images.c.download_status.label("image_status"),
        ]
        join = join.outerjoin(
            goods_categories, goods_categories.c.goods_id == goods.c.goods_id
        ).outerjoin(product_categories, product_categories.c.id == goods_categories.c.category_id)
    else:
        fields += [
            literal(None).label("category_id"),
            literal(None).label("category_name"),
            shops.c.seller_id,
            literal(None).label("current_price"),
            literal(None).label("image_status"),
        ]
    query = select(*fields).select_from(join)
    if include_collected:
        query = query.where(entity.c.deleted_at.is_(None))
        if category_scope:
            members = select(goods_categories.c.goods_id).where(
                goods_categories.c.category_id == category_scope
            )
            if kind == "goods":
                query = query.where(goods.c.goods_id.in_(members))
            else:
                query = query.where(
                    shops.c.seller_id.in_(
                        select(goods.c.seller_id).where(goods.c.goods_id.in_(members))
                    )
                )
    return query.subquery("monitor")


def monitor_list(conn, kind, query, *, summary_only=False):
    if (
        kind not in TABLES
        or kind == "shop"
        and any(
            getattr(query, key) is not None
            for key in (
                "category",
                "shop_text",
                "price_min",
                "price_max",
                "shop_sales_min",
                "shop_sales_max",
                "shop_growth_min",
                "shop_growth_max",
            )
        )
    ):
        raise CoreError("INVALID_FILTER", "validation")
    from xhs_platform.workbench.visibility import context, personal_filter_ids, visible_base

    table = visible_base(conn, kind, personal_filter_ids(conn, kind, query.view))
    if query.view == "sales-7d":
        from xhs_platform.web_query.seven_day_sales import seven_day_sales

        weekly = seven_day_sales(conn, kind)
        table = select(table, *(c for c in weekly.c if c.name != "platform_id")).join(
            weekly, weekly.c.platform_id == table.c.platform_id
        ).subquery("visible_seven_day_sales")
    elif query.sort_by == "seven_day_sales":
        raise CoreError("INVALID_SORT", "validation")
    base = select(table)
    if query.view == "favorites":
        base = base.where(table.c.is_favorite) if context(conn) else base.where(literal(False))
    if query.view == "mine":
        base = base.where(table.c.is_mine) if context(conn) else base.where(literal(False))
    if query.category == "none":
        base = base.where(table.c.category_id.is_(None))
    elif query.category:
        base = base.where(table.c.category_id == query.category)
    if query.monitor_status:
        base = base.where(table.c.monitor_status == query.monitor_status)
    else:
        base = base.where(table.c.monitor_status != "removed")
    version=(conn.info.get('display_dataset') or {}).get('calculation_version') or active_version()
    if version.startswith('monitor-growth-v3') and query.view in ('growth','low-fan'):
        recent=query.activity_scope=='recent' or query.view=='growth'
        base=base.where(table.c.monitor_status=='active')
        if recent:
            base=base.where(table.c.metric_context['current_qualified'].astext=='true',
                table.c.estimated_24h_growth.is_not(None))
        if query.view=='low-fan':
            base=base.where(table.c.current_fans<LOW_FAN_LIMIT,
                table.c.current_sales>=100 if kind=='goods' else and_(table.c.current_sales>1000,table.c.sales_precision=='exact'),
                table.c.metric_context['fans_qualified' if recent else 'fans_known'].astext=='true')
            if recent:base=base.where(table.c.estimated_24h_growth>0)
    elif kind == "shop" and query.view == "low-fan":
        base = base.where(
            table.c.monitor_status == "active",
            table.c.current_fans < LOW_FAN_LIMIT,
            table.c.fans_source.is_not(None),
            table.c.sales_precision == "exact",
            table.c.current_sales > 1000,
        )
    elif query.view in ("growth", "low-fan"):
        if kind == "goods":
            base = base.where(table.c.estimated_24h_growth.is_not(None))
        ranking_name = (
            "low-fan-high-sales"
            if query.view == "low-fan"
            else "goods-growth"
            if kind == "goods"
            else "shop-growth"
        )
        if context(conn):
            base = base.where(
                table.c.monitor_status == "active", table.c.estimated_24h_growth.is_not(None)
            )
            if query.view == "low-fan":
                base = base.where(
                    table.c.current_fans < LOW_FAN_LIMIT,
                    table.c.current_sales >= 100,
                    table.c.fans_source.is_not(None),
                )
        else:
            eligible, _ = ranking_select(ranking_name)
            base = base.where(table.c.platform_id.in_(select(eligible.subquery().c.platform_id)))
    if query.text:
        escaped = query.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        fields = [table.c.name]
        if kind == "goods":
            fields.append(table.c.shop_name)
        base = base.where(or_(*(c.ilike("%" + escaped + "%", escape="\\") for c in fields)))
    for field, value in (("name", query.name_text), ("shop_name", query.shop_text)):
        if value:
            escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            base = base.where(table.c[field].ilike("%" + escaped + "%", escape="\\"))
    for prefix, column in (
        ("price", "current_price"),
        ("sales", "current_sales"),
        ("fans", "current_fans"),
        ("growth", "estimated_24h_growth"),
        ("shop_sales", "shop_sales"),
        ("shop_growth", "shop_growth"),
        ("ratio", "sales_fans_ratio"),
    ):
        for suffix in ("min", "max"):
            value = getattr(query, f"{prefix}_{suffix}")
            if value is not None:
                base = base.where(
                    table.c[column] >= value if suffix == "min" else table.c[column] <= value
                )
    for value, predicate in [
        (
            query.success_from,
            table.c.last_success_at >= query.success_from if query.success_from else None,
        ),
        (
            query.success_to,
            table.c.last_success_at <= query.success_to if query.success_to else None,
        ),
        (query.sales_precision, table.c.sales_precision == query.sales_precision),
    ]:
        if value is not None:
            base = base.where(predicate)
    sort = query.sort_by or (
        "seven_day_sales"
        if query.view == "sales-7d"
        else "current_sales"
        if conn.info.get("include_collected") and query.view == "all"
        else "current_sales"
        if query.view == "low-fan" and (kind == "shop" or query.activity_scope=='historical')
        else "estimated_24h_growth"
        if query.view in ("growth", "low-fan")
        else "created_at"
    )
    if kind == "shop" and sort in (
        "current_price",
        "estimated_daily_revenue",
        "category_name",
        "shop_name",
        "shop_sales",
        "shop_growth",
    ):
        raise CoreError("INVALID_SORT", "validation")
    if sort == "estimated_daily_revenue":
        # Keep full decimal precision for database-wide ordering and cursor boundaries.
        revenue = (table.c.estimated_24h_growth * table.c.current_price).label(sort)
        base = base.add_columns(revenue)
        sort_column = revenue
    else:
        sort_column = table.c[sort]
    cols = [(sort_column, query.sort_direction == "asc")]
    if query.view == "low-fan" and not query.sort_by:
        cols += (
            [(table.c.current_fans, True)] if kind == "shop" else [(table.c.current_sales, False)]
        )
    cols += [(table.c.platform_id, True)]
    if summary_only:
        # Dashboard boards use only their top items, never page totals/boundaries.
        if query.cursor or query.page:raise CoreError('INVALID_CURSOR','validation')
        ordered=[(col.asc() if asc else col.desc()).nulls_last() for col,asc in cols]
        result={"items":[decimal_row(r) for r in conn.execute(base.order_by(*ordered).limit(query.limit)).mappings()]}
    else:
        result = paged(conn, base, cols, query, f"monitor-{kind}")
    for row in result["items"]:
        row["ineligible_reason"] = (
            None if row["estimated_24h_growth"] is not None else row["ineligible_reason"]
        )
        row["cover_url"] = (
            f"/api/v1/monitoring/goods/{quote(row['platform_id'], safe='')}/cover"
            if kind == "goods" and row["image_status"] == "saved"
            else None
        )
    if conn.info.get('display_dataset'):
        for row in result['items']:
            if row.get('cover_url'):row['cover_url']+='?dataset_id='+str(conn.info['display_dataset']['id'])
    result["items"] = [monitor_links(kind, row) for row in result["items"]]
    return result
