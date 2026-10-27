"""Explicit, independent goods and shop monitor enrollment."""

import os
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit, entity
from xhs_platform.contracts.core import CoreError, Source
from xhs_platform.db.catalog_schema import goods, shops, source_hits
from xhs_platform.monitoring.candidates import preview
from xhs_platform.monitoring.covers import queue_cover
from xhs_platform.monitoring.schema import goods_images, goods_monitor_targets, shop_monitor_targets

SHANGHAI = ZoneInfo("Asia/Shanghai")
TABLES = {"goods": goods_monitor_targets, "shop": shop_monitor_targets}
KEYS = {"goods": "goods_id", "shop": "seller_id"}


def next_slot(now: datetime):
    local = now.astimezone(SHANGHAI)
    return datetime.combine(local.date() + timedelta(days=1), time(int(os.environ.get("XHS_MONITOR_SCHEDULE_HOUR", "0"))), SHANGHAI)


def add_target(
    conn,
    kind,
    platform_id,
    *,
    add_source,
    reason=None,
    keyword_id=None,
    task_id=None,
    source_goods_id=None,
    include_shop=False,
    canonical_url=None,
):
    now = conn.scalar(select(func.clock_timestamp()))
    catalog_row, _ = entity(conn, kind, platform_id, now)
    if catalog_row["deleted_at"] is not None:
        raise CoreError("MONITOR_ENTITY_DELETED", "conflict")
    if canonical_url:
        catalog_table = goods if kind == "goods" else shops
        url_field = "goods_url" if kind == "goods" else "shop_url"
        conn.execute(
            update(catalog_table)
            .where(catalog_table.c[KEYS[kind]] == platform_id)
            .where(catalog_table.c[url_field].is_(None))
            .values(**{url_field: canonical_url})
        )
    table, key = TABLES[kind], KEYS[kind]
    inserted = conn.scalar(
        insert(table)
        .values(
            **{
                key: platform_id,
                "add_source": add_source,
                "add_reason": reason,
                "source_keyword_id": keyword_id,
                "source_task_id": task_id,
                "source_goods_id": source_goods_id,
                "include_shop": include_shop,
                "next_scheduled_slot": next_slot(now),
            }
        )
        .on_conflict_do_nothing(index_elements=[key])
        .returning(table.c.id)
    )
    if inserted is None and kind == "goods" and include_shop:
        conn.execute(
            update(goods_monitor_targets)
            .where(goods_monitor_targets.c.goods_id == platform_id)
            .values(include_shop=True)
        )
    return bool(inserted)


def _source(conn, kind, platform_id, source_type, source_ref, url=None):
    now = conn.scalar(select(func.clock_timestamp()))
    source = Source(source_type=source_type, source_ref=source_ref)
    conn.execute(
        insert(source_hits)
        .values(
            hit_key=source.key(kind, platform_id),
            entity_type=kind,
            entity_platform_id=platform_id,
            source_type=source_type,
            source_ref=source.source_ref,
            hit_at=now,
            metadata_json={"canonical_url": url} if url else {},
        )
        .on_conflict_do_nothing(index_elements=["hit_key"])
    )


def commit_preview(
    conn,
    *,
    expected_digest,
    include_shops=True,
    add_reason=None,
    links=None,
    task_id=None,
    keyword_id=None,
    minimum_sales=None,
    limit=500,
):
    result = preview(
        conn,
        links=links,
        task_id=task_id,
        keyword_id=keyword_id,
        minimum_sales=minimum_sales,
        limit=limit,
    )
    if result["preview_digest"] != expected_digest:
        raise CoreError("MONITOR_PREVIEW_CHANGED", "conflict")
    add_source = "user_specified" if links else "condition_filter"
    counts = {"goods_added": 0, "shops_added": 0, "already_present": 0, "pending_seller": 0}
    linked_shops = {}
    for item in result["items"]:
        kind, platform_id = item["kind"], item["platform_id"]
        if kind == "shop":
            linked_shops[platform_id] = None
            continue
        if links:
            _source(conn, kind, platform_id, "manual_link", platform_id, item["canonical_url"])
        added = add_target(
            conn,
            "goods",
            platform_id,
            add_source=add_source,
            reason=add_reason,
            keyword_id=keyword_id,
            task_id=task_id,
            include_shop=include_shops,
            canonical_url=item["canonical_url"],
        )
        counts["goods_added" if added else "already_present"] += 1
        queue_cover(conn, platform_id)
        if include_shops:
            if item.get("seller_id"):
                linked_shops.setdefault(item["seller_id"], platform_id)
            else:
                counts["pending_seller"] += 1
    for seller_id, source_goods_id in sorted(linked_shops.items()):
        shop_url = f"https://www.xiaohongshu.com/shop/{seller_id}"
        if source_goods_id:
            _source(conn, "shop", seller_id, "goods_shop", source_goods_id)
        elif links:
            _source(conn, "shop", seller_id, "manual_link", seller_id, shop_url)
        added = add_target(
            conn,
            "shop",
            seller_id,
            add_source=add_source,
            reason=add_reason,
            keyword_id=keyword_id,
            task_id=task_id,
            source_goods_id=source_goods_id,
            canonical_url=shop_url,
        )
        counts["shops_added" if added else "already_present"] += 1
    if include_shops:
        from .enrollment import associate_shop
        for item in result['items']:
            if item['kind']=='goods':associate_shop(conn,item['platform_id'])
    audit(
        conn,
        "monitor_add",
        "Explicit monitor preview committed",
        counts["goods_added"] + counts["shops_added"],
        target_type="monitor",
        target_ref=expected_digest,
    )
    return {"status": "committed", "preview_digest": expected_digest, **counts}


def control_target(conn, kind, platform_id, action):
    if kind not in TABLES or action not in ("pause", "resume", "remove", "skip-next"):
        raise CoreError("INVALID_PAYLOAD", "validation")
    table, key = TABLES[kind], KEYS[kind]
    now = conn.scalar(select(func.clock_timestamp()))
    status = {"pause": "paused", "resume": "active", "remove": "removed", "skip-next": "active"}[action]
    values = {"status": status, "updated_at": now}
    if action == "resume":
        values.update(next_scheduled_slot=next_slot(now), next_retry_at=None)
    elif action == "remove":
        values.update(next_scheduled_slot=None, next_retry_at=None)
    elif action == "skip-next":
        # Skip the next scheduled slot (e.g. after a same-day manual run) so the
        # following 0:00 batch does not re-collect; the slot after that resumes.
        values.update(next_scheduled_slot=next_slot(next_slot(now)), next_retry_at=None)
    changed = conn.scalar(
        update(table).where(table.c[key] == platform_id).values(**values).returning(table.c.id)
    )
    if changed is None:
        raise CoreError("MONITOR_TARGET_NOT_FOUND", "validation")
    if kind == "goods":
        conn.execute(
            update(goods_images)
            .where(goods_images.c.goods_id == platform_id)
            .values(delete_after=now + timedelta(days=30) if action == "remove" else None)
        )
    audit(conn, "monitor_" + action, "Independent monitor target lifecycle", 1, target_type=kind, target_ref=platform_id)
    return {"kind": kind, "platform_id": platform_id, "status": status}


def list_targets(conn, kind, limit=50, after_id=None, status=None):
    if kind not in TABLES or not 1 <= limit <= 100:
        raise CoreError("INVALID_PAYLOAD", "validation")
    table = TABLES[kind]
    query = select(table)
    if after_id is not None:
        query = query.where(table.c.id > after_id)
    if status:
        query = query.where(table.c.status == status)
    rows = [dict(row) for row in conn.execute(query.order_by(table.c.id).limit(limit + 1)).mappings()]
    next_id = rows[limit - 1]["id"] if len(rows) > limit else None
    rows = rows[:limit]
    for row in rows:
        row["id"] = str(row["id"])
    return {"items": rows, "next_id": str(next_id) if next_id is not None else None}
