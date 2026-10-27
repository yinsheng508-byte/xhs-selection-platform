"""Shared catalog and monitoring, with personal views applied before SQL pagination.

The catalog connection remains read-only. Personal facts live in the primary
monitoring database; submitted objects are shared, while My monitors and favorites
remain scoped to the requesting account.
"""

import json
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import Boolean, Text, any_, case, cast, column, func, literal, select, union_all
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.sql.sqltypes import NullType

from xhs_platform.db.catalog_schema import goods, shops

from .schema import accounts, favorites, watchlists

MANUAL_CATEGORY_ID = str(uuid5(NAMESPACE_URL, "xhs-workbench:student-manual-monitoring"))
MANUAL_CATEGORY_NAME = "学员手动监控"


def manual_goods_ids(conn):
    """Classification is shared; the existing account watchlists retain ownership."""
    ctx = context(conn)
    if not ctx:
        return set()
    if ctx.get("single"):
        return set()  # Source and personal membership no longer replace content category.
    if "student_manual_goods" not in ctx:
        ctx["student_manual_goods"] = set(ctx["primary"].scalars(
            select(watchlists.c.platform_id).join(
                accounts, accounts.c.id == watchlists.c.account_id
            ).where(watchlists.c.target_type == "goods", accounts.c.role == "student")
        ))
    return ctx["student_manual_goods"]


def context(conn):
    return conn.info.get("workbench_visibility")


def memberships(conn, kind):
    ctx = context(conn)
    if not ctx:
        return set()
    cache_key = kind
    if cache_key in ctx["members"]:
        return ctx["members"][cache_key]
    primary, account = ctx["primary"], ctx["account"]
    condition = watchlists.c.account_id == account["id"]
    ids = set(
        primary.scalars(
            select(watchlists.c.platform_id).where(condition, watchlists.c.target_type == kind)
        )
    )
    if kind == "shop":
        owned_goods = select(watchlists.c.platform_id).where(
            condition, watchlists.c.target_type == "goods"
        )
        ids.update(
            primary.scalars(
                select(goods.c.seller_id).where(
                    goods.c.goods_id.in_(owned_goods), goods.c.seller_id.is_not(None)
                )
            )
        )
        if ctx["catalog"]:
            goods_ids = memberships(conn, "goods")
            ids.update(
                conn.scalars(
                    select(goods.c.seller_id).where(
                        goods.c.goods_id == any_(cast(list(goods_ids), ARRAY(Text()))),
                        goods.c.seller_id.is_not(None),
                    )
                )
            )
    ctx["members"][cache_key] = ids
    return ids


def shared_memberships(conn, kind):
    ctx = context(conn)
    primary = ctx["primary"]
    ids = set(
        primary.scalars(select(watchlists.c.platform_id).where(watchlists.c.target_type == kind))
    )
    from xhs_platform.monitoring.targets import TABLES

    public_targets = TABLES[kind]
    public_key = "goods_id" if kind == "goods" else "seller_id"
    ids.update(
        primary.scalars(
            select(public_targets.c[public_key]).where(
                public_targets.c.add_source == "server_catalog"
            )
        )
    )
    if kind == "shop":
        goods_ids = select(watchlists.c.platform_id).where(watchlists.c.target_type == "goods")
        ids.update(
            primary.scalars(
                select(goods.c.seller_id).where(
                    goods.c.goods_id.in_(goods_ids), goods.c.seller_id.is_not(None)
                )
            )
        )
        if ctx["catalog"]:
            watched = set(primary.scalars(goods_ids))
            ids.update(
                conn.scalars(
                    select(goods.c.seller_id).where(
                        goods.c.goods_id == any_(cast(list(watched), ARRAY(Text()))),
                        goods.c.seller_id.is_not(None),
                    )
                )
            )
    if kind == "shop":
        from xhs_platform.monitoring.schema import goods_monitor_targets

        ids.update(
            primary.scalars(
                select(goods.c.seller_id)
                .join(goods_monitor_targets, goods.c.goods_id == goods_monitor_targets.c.goods_id)
                .where(
                    goods_monitor_targets.c.add_source == "server_catalog",
                    goods.c.seller_id.is_not(None),
                )
            )
        )
    return ids


def _single_shared_ids(kind):
    """The same shared membership, evaluated inside the one primary database."""
    from xhs_platform.monitoring.targets import KEYS, TABLES

    target = TABLES[kind]
    sources = [
        select(watchlists.c.platform_id).where(watchlists.c.target_type == kind),
        select(target.c[KEYS[kind]]).where(target.c.add_source == "server_catalog"),
    ]
    if kind == "shop":
        watched_goods = select(watchlists.c.platform_id).where(watchlists.c.target_type == "goods")
        sources.append(select(goods.c.seller_id).where(
            goods.c.goods_id.in_(watched_goods), goods.c.seller_id.is_not(None)))
        published_goods = TABLES["goods"]
        sources.append(select(goods.c.seller_id).join(
            published_goods, goods.c.goods_id == published_goods.c.goods_id).where(
                published_goods.c.add_source == "server_catalog", goods.c.seller_id.is_not(None)))
    from .schema import catalog_visibility as eligibility

    legacy = union_all(*sources).subquery("legacy_shared_ids")
    return union_all(
        select(eligibility.c.platform_id).where(
            eligibility.c.target_type == kind, eligibility.c.status == "shared"),
        select(legacy.c[0]).where(~select(eligibility.c.platform_id).where(
            eligibility.c.target_type == kind,
            eligibility.c.platform_id == legacy.c[0]).exists()),
    )


def edition_allowed(kind,platform_id):
    """Membership was frozen at publication; only current revocations can remove it.

    Checking the small deny sets avoids rebuilding the entire legacy shared union
    for every list count and image. Hard deletion is fenced by catalog fact FKs.
    """
    from .schema import catalog_visibility
    from xhs_platform.monitoring.targets import TABLES,KEYS
    entity=goods if kind=='goods' else shops;target=TABLES[kind];key=KEYS[kind]
    return (~platform_id.in_(select(catalog_visibility.c.platform_id).where(
        catalog_visibility.c.target_type==kind,catalog_visibility.c.status!='shared'))
        & ~platform_id.in_(select(entity.c[key]).where(entity.c.deleted_at.is_not(None)))
        & ~platform_id.in_(select(target.c[key]).where(target.c.status=='removed')))


def visible_base(conn, kind, platform_ids=None):
    # The context belongs to one read-only HTTP transaction, never another user
    # or request. Dashboard queries can reuse its prepared relation safely.
    ctx = context(conn)
    cache = ctx.get("bases") if ctx else None
    key = kind if platform_ids is None else (kind, tuple(sorted(set(platform_ids))))
    if cache is not None and key in cache:
        return cache[key]
    result = _visible_base(conn, kind, platform_ids)
    if ctx and ctx.get('single') and not conn.info.get('display_dataset'):
        # Resolve visibility/current facts once before filters. Pushing status or
        # growth through these outer joins makes PG repeatedly scan seller history.
        # A SQL materialization within this read-only transaction is not a cache/table.
        result = select(result).cte().prefix_with('MATERIALIZED')
    if cache is not None:
        cache[key] = result
    return result


def _visible_base(conn, kind, platform_ids=None):
    from xhs_platform.web_query.monitor_list import monitor_base

    ctx = context(conn)
    if conn.info.get('display_dataset'):
        from xhs_platform.display.service import projection
        public=projection(conn,kind)
    else:
        public = monitor_base(
            kind, conn.info.get("include_collected", False), None if ctx and ctx.get("single") else conn.info.get("catalog_category_id")
        )
    if platform_ids is not None:
        public = select(public).where(
            public.c.platform_id == any_(cast(list(platform_ids), ARRAY(Text())))
        ).subquery("requested_monitor")
    ctx = context(conn)
    if not ctx:
        return public
    own = memberships(conn, kind)
    manual = manual_goods_ids(conn) if kind == "goods" else set()
    manual_condition = public.c.platform_id == any_(cast(list(manual), ARRAY(Text())))
    favorite_ids = set(
        ctx["primary"].scalars(
            select(favorites.c.platform_id).where(
                favorites.c.account_id == ctx["account"]["id"], favorites.c.target_type == kind
            )
        )
    )
    if not ctx["catalog"]:
        if ctx.get('single'):
            # Uploaded-only records stay private; preserve existing shared enrollment.
            condition=edition_allowed(kind,public.c.platform_id) if conn.info.get('display_dataset') else public.c.platform_id.in_(_single_shared_ids(kind))
            public=select(public).where(condition).subquery('single_shared_monitor')
            manual_condition = public.c.platform_id == any_(cast(list(manual),ARRAY(Text())))
        # All monitoring objects are public; ownership only filters My monitors.
        columns = []
        for c in public.c:
            value = c
            if kind == "goods" and c.name == "category_id":
                value = case((manual_condition, cast(literal(MANUAL_CATEGORY_ID), c.type)), else_=c)
            elif kind == "goods" and c.name == "category_name":
                value = case((manual_condition, MANUAL_CATEGORY_NAME), else_=c)
            columns.append(value.label(c.name))
        return select(
            *columns,
            (public.c.platform_id == any_(cast(list(own), ARRAY(Text())))).label("is_mine"),
            (public.c.platform_id == any_(cast(list(favorite_ids), ARRAY(Text())))).label(
                "is_favorite"
            ),
        ).subquery("visible_monitor")
    shared = shared_memberships(conn, kind)
    if platform_ids is not None:
        shared = shared.intersection(platform_ids)
    from xhs_platform.categories.schema import goods_categories
    from xhs_platform.monitoring.observations import TABLES as OBS
    from xhs_platform.monitoring.targets import KEYS, TABLES

    entity, key = (goods if kind == "goods" else shops), KEYS[kind]
    public_members = select(entity.c[key]).where(
        entity.c.deleted_at.is_(None),
        entity.c[key] == any_(cast(list(shared), ARRAY(Text()))),
    )
    scope = conn.info.get("catalog_category_id")
    if scope:
        members = select(goods_categories.c.goods_id).where(goods_categories.c.category_id == scope)
        public_members = public_members.where(
            goods.c.goods_id.in_(members) if kind == "goods" else
            shops.c.seller_id.in_(select(goods.c.seller_id).where(goods.c.goods_id.in_(members)))
        )
    public_ids = set(conn.scalars(public_members))
    target, obs = TABLES[kind], OBS[kind]
    successful = select(obs.c.id).where(
        obs.c[key] == target.c[key],
        obs.c.fetch_status.in_(("success", "partial_success")),
        obs.c.sales_value.is_not(None),
        obs.c.origin == "native_monitor",
    ).exists()
    # Most newly enrolled catalog products have no monitor observation yet.
    # Read only their status fields, rather than hydrating and discarding the
    # complete product/shop/history projection for every one of them.
    state_fields = (
        "monitor_status", "created_at", "next_scheduled_slot", "next_retry_at",
        "last_failure_code", "last_failure_message",
    )
    pending = {
        r["platform_id"]: {key: value for key, value in r.items() if value is not None}
        for r in ctx["primary"].execute(select(
            target.c[key].label("platform_id"),
            target.c.status.label("monitor_status"),
            target.c.created_at,
            target.c.next_scheduled_slot,
            target.c.next_retry_at,
            target.c.last_failure_code,
            target.c.last_failure_message,
            target.c.unavailable_at,
        ).where(
            target.c[key] == any_(cast(list(public_ids), ARRAY(Text()))), ~successful
        )).mappings()
    }
    primary_base = monitor_base(kind)
    rows = [
        dict(r)
        for r in ctx["primary"]
        .execute(
            select(primary_base).where(
                primary_base.c.platform_id == any_(cast(list(shared - pending.keys()), ARRAY(Text())))
            )
        )
        .mappings()
    ]
    # Before a first monitoring observation, retain the existing public
    # catalog facts. No synthetic observations or growth points are created.
    replaced = {r["platform_id"] for r in rows}
    cols = [column(c.name, Text() if isinstance(c.type, NullType) else c.type) for c in public.c]
    cols += [column("is_mine", Boolean()), column("is_favorite", Boolean())]
    for row in rows:
        mine = row["platform_id"] in own
        row.update(is_mine=mine, is_favorite=row["platform_id"] in favorite_ids)
        if row["platform_id"] in manual:
            row.update(category_id=MANUAL_CATEGORY_ID, category_name=MANUAL_CATEGORY_NAME)
    # One typed JSON parameter avoids bind count limits; the public rows never
    # leave PostgreSQL and global ordering/pagination still happens in SQL.
    records = (
        func.jsonb_to_recordset(literal(json.loads(json.dumps(rows, default=str)), type_=JSONB))
        .table_valued(*cols)
        .render_derived(name="personal", with_types=True)
    )
    pending_values = (
        func.jsonb_to_recordset(literal(
            json.loads(json.dumps(list(pending.values()), default=str)), type_=JSONB
        ))
        .table_valued(
            column("platform_id", Text()),
            *[column(field, public.c[field].type) for field in state_fields],
            column("unavailable_at", target.c.unavailable_at.type),
        ).render_derived(name="pending_monitor", with_types=True)
    )
    public_relation = public.outerjoin(
        pending_values, public.c.platform_id == pending_values.c.platform_id
    ) if pending else public
    source_cols = []
    for c in public.c:
        value = cast(c, Text) if isinstance(c.type, NullType) else c
        if kind == "goods" and c.name == "category_id":
            value = case(
                (
                    manual_condition,
                    cast(literal(MANUAL_CATEGORY_ID), cols[list(public.c.keys()).index(c.name)].type),
                ),
                else_=value,
            )
        elif kind == "goods" and c.name == "category_name":
            value = case(
                (manual_condition, MANUAL_CATEGORY_NAME),
                else_=value,
            )
        elif c.name in state_fields and pending:
            value = case(
                (
                    pending_values.c.platform_id.is_not(None), pending_values.c[c.name],
                ),
                else_=value,
            )
        elif c.name in ("latest_observed_at", "latest_fetch_status") and pending:
            unavailable = (
                (pending_values.c.monitor_status == "unavailable")
                & pending_values.c.unavailable_at.is_not(None)
            )
            value = case((
                unavailable,
                pending_values.c.unavailable_at if c.name == "latest_observed_at"
                else literal("unavailable"),
            ), else_=value)
        elif c.name == "ineligible_reason" and pending:
            value = case(
                (pending_values.c.platform_id.is_not(None), "BASELINE_ONLY"),
                else_=value,
            )
        source_cols.append(value.label(c.name))
    return union_all(
        select(
            *source_cols,
            (public.c.platform_id == any_(cast(list(own), ARRAY(Text())))).label("is_mine"),
            (public.c.platform_id == any_(cast(list(favorite_ids), ARRAY(Text())))).label(
                "is_favorite"
            ),
        ).select_from(public_relation).where(~(public.c.platform_id == any_(cast(list(replaced), ARRAY(Text()))))),
        select(*[records.c[c.name] for c in public.c], records.c.is_mine, records.c.is_favorite),
    ).subquery("visible_monitor")


def target_connection(conn, kind, platform_id):
    """Authorize once on the visible relation, then select the matching fact store."""
    ctx = context(conn)
    if not ctx:
        return conn
    base = visible_base(conn, kind, [platform_id])
    row = conn.execute(
        select(base.c.platform_id, base.c.current_observation_id).where(
            base.c.platform_id == platform_id
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Monitor target not found")
    if ctx["catalog"] and platform_id in shared_memberships(conn, kind):
        from xhs_platform.web_query.monitor_list import monitor_base

        primary = monitor_base(kind)
        raw = (
            ctx["primary"]
            .execute(
                select(primary.c.current_observation_id, primary.c.monitor_status).where(primary.c.platform_id == platform_id)
            )
            .first()
        )
        public = monitor_base(kind, True, conn.info.get("catalog_category_id"))
        if raw and (
            raw[0] is not None
            or raw.monitor_status == "unavailable"
            or not conn.scalar(
                select(public.c.platform_id).where(public.c.platform_id == platform_id)
            )
        ):
            return ctx["primary"]
    return conn


def personal_filter_ids(conn, kind, view):
    """Only personal views have an exact, small candidate set before pagination."""
    ctx = context(conn)
    if ctx is None:
        return None
    if view == "mine":
        return memberships(conn, kind)
    if view == "favorites":
        return set(ctx["primary"].scalars(select(favorites.c.platform_id).where(
            favorites.c.account_id == ctx["account"]["id"], favorites.c.target_type == kind
        )))
    return None


def cover_connection(conn, platform_id):
    """Authorize one image by indexed membership, without list/growth projections."""
    from xhs_platform.categories.schema import goods_categories
    from xhs_platform.monitoring.schema import goods_monitor_observations, goods_monitor_targets

    ctx = context(conn)
    if not ctx:
        return conn
    primary = ctx["primary"]
    if ctx.get("single"):
        allowed = conn.scalar(select(goods.c.goods_id).where(
            goods.c.goods_id == platform_id, goods.c.deleted_at.is_(None),
            ~goods.c.goods_id.in_(select(goods_monitor_targets.c.goods_id).where(goods_monitor_targets.c.status=="removed")),
            goods.c.goods_id.in_(_single_shared_ids("goods"))))
        if allowed is None:
            raise HTTPException(404, "Monitor target not found")
        return conn
    target = primary.execute(
        select(goods_monitor_targets.c.add_source)
        .join(goods, goods.c.goods_id == goods_monitor_targets.c.goods_id)
        .where(goods_monitor_targets.c.goods_id == platform_id)
    ).first()
    if not ctx["catalog"]:
        if ctx.get('single') and target is not None:
            public_target = target.add_source == 'server_catalog' or primary.scalar(select(watchlists.c.platform_id).where(watchlists.c.target_type=='goods',watchlists.c.platform_id==platform_id).limit(1)) is not None
            if not public_target:raise HTTPException(404,'Monitor target not found')
        if target is None:
            raise HTTPException(404, "Monitor target not found")
        return conn
    query = select(goods.c.id).where(
        goods.c.goods_id == platform_id, goods.c.deleted_at.is_(None)
    )
    scope = conn.info.get("catalog_category_id")
    if scope:
        query = query.where(goods.c.goods_id.in_(
            select(goods_categories.c.goods_id).where(goods_categories.c.category_id == scope)
        ))
    public = conn.scalar(query) is not None
    shared = target is not None and (
        target.add_source == "server_catalog"
        or primary.scalar(select(watchlists.c.platform_id).where(
            watchlists.c.target_type == "goods", watchlists.c.platform_id == platform_id
        ).limit(1)) is not None
    )
    if shared:
        success = primary.scalar(select(goods_monitor_observations.c.id).where(
            goods_monitor_observations.c.goods_id == platform_id,
            goods_monitor_observations.c.fetch_status.in_(("success", "partial_success")),
            goods_monitor_observations.c.sales_value.is_not(None),
            goods_monitor_observations.c.origin == "native_monitor",
        ).limit(1)) is not None
        if success or not public:
            return primary
    if public:
        return conn
    raise HTTPException(404, "Monitor target not found")


def personal_summary(conn):
    ctx = context(conn)
    if not ctx:
        return None
    from xhs_platform.web_query.monitor_list import monitor_list
    from xhs_platform.web_query.monitor_models import MonitorQuery

    return {
        "category_id": MANUAL_CATEGORY_ID,
        "name": MANUAL_CATEGORY_NAME,
        "goods": len(memberships(conn, "goods")),
        "shops": len(memberships(conn, "shop")),
        "items": monitor_list(conn, "goods", MonitorQuery(view="mine", limit=3))["items"],
    }
