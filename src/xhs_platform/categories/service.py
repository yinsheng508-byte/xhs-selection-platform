from uuid import uuid4

from sqlalchemy import Text, and_, cast, delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by, insert

from xhs_platform.catalog.store import audit
from xhs_platform.contracts.core import CoreError, digest, normalize_keyword
from xhs_platform.db.catalog_schema import goods
from xhs_platform.monitoring.schema import goods_images
from xhs_platform.monitoring.schema import goods_monitor_targets as targets
from xhs_platform.monitoring.targets import next_slot
from xhs_platform.web_query.pagination import decimal_row, paged

from .schema import goods_categories as membership
from .schema import product_categories as categories


def write_lock(conn):
    # Only category edits/enrollment share this short transaction lock, not collectors.
    conn.execute(select(func.pg_advisory_xact_lock(0x58485343)))


def require_category(conn, category_id):
    row = conn.execute(select(categories).where(categories.c.id == category_id)).mappings().first()
    if row is None:
        raise CoreError("CATEGORY_NOT_FOUND", "validation", "分类不存在或已删除")
    return row


def list_categories(conn):
    count = (
        select(membership.c.category_id, func.count().label("goods_count"))
        .join(goods, goods.c.goods_id == membership.c.goods_id)
        .where(goods.c.deleted_at.is_(None))
        .group_by(membership.c.category_id)
        .subquery()
    )
    query = select(
        categories, func.coalesce(count.c.goods_count, 0).label("goods_count")
    ).outerjoin(count, count.c.category_id == categories.c.id)
    from xhs_platform.workbench.visibility import (
        MANUAL_CATEGORY_ID,
        MANUAL_CATEGORY_NAME,
        context,
        visible_base,
    )

    ctx = context(conn)
    counts = {}
    if ctx:
        # Options and counts must describe the same shared goods as the list.
        visible = visible_base(conn, "goods")
        counts = dict(conn.execute(select(
            visible.c.category_id, func.count()
        ).where(visible.c.monitor_status != "removed").group_by(visible.c.category_id)).all())
        counts = {str(key): count for key, count in counts.items()}
    scope = conn.info.get("catalog_category_id")
    if scope:
        allowed = categories.c.id == scope
        if ctx and ctx.get("single"):
            # The legacy preview scope does not include newly published categories.
            allowed = allowed | cast(categories.c.id, Text).in_(counts)
        query = query.where(allowed)
    rows = conn.execute(query.order_by(categories.c.created_at, categories.c.id)).mappings()
    result = [decimal_row(row) for row in rows]
    if ctx:
        for item in result:
            item["goods_count"] = str(counts.get(str(item["id"]), 0))
        from datetime import UTC, datetime

        if not ctx.get("single"):
            result.append({
            "id": MANUAL_CATEGORY_ID,
            "name": MANUAL_CATEGORY_NAME,
            "normalized_name": MANUAL_CATEGORY_NAME,
            "goods_count": str(counts.get(MANUAL_CATEGORY_ID, 0)),
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
            })
    return {"items": result}


def save_category(conn, name, category_id=None):
    write_lock(conn)
    if category_id:
        require_category(conn, category_id)
    normalized = normalize_keyword(name).casefold()
    if normalized in {"无", "全部"}:
        raise CoreError(
            "CATEGORY_NAME_RESERVED", "validation", "“无”和“全部”为筛选项，请使用其他分类名"
        )
    existing = conn.scalar(
        select(categories.c.id).where(categories.c.normalized_name == normalized)
    )
    if existing is not None and str(existing) != str(category_id):
        raise CoreError("CATEGORY_NAME_EXISTS", "validation", "已有同名分类")
    if category_id:
        conn.execute(
            update(categories)
            .where(categories.c.id == category_id)
            .values(name=name, normalized_name=normalized)
        )
    else:
        category_id = uuid4()
        conn.execute(
            insert(categories).values(id=category_id, name=name, normalized_name=normalized)
        )
    audit(
        conn,
        "category_save",
        "Saved user product category",
        1,
        actor_type="web",
        target_type="category",
        target_ref=str(category_id),
    )
    return {"status": "saved", "affected_count": "1"}


def remove_category(conn, category_id):
    write_lock(conn)
    require_category(conn, category_id)
    count = conn.scalar(
        select(func.count()).select_from(membership).where(membership.c.category_id == category_id)
    )
    conn.execute(delete(categories).where(categories.c.id == category_id))
    audit(
        conn,
        "category_delete",
        "Removed category; products and monitors retained",
        count,
        actor_type="web",
        target_type="category",
        target_ref=str(category_id),
    )
    return {"status": "deleted", "affected_count": str(count)}


def assign_goods(conn, body):
    write_lock(conn)
    if body.category_id:
        require_category(conn, body.category_id)
    ids = sorted(set(body.goods_ids))
    found = set(
        conn.scalars(
            select(goods.c.goods_id).where(goods.c.goods_id.in_(ids), goods.c.deleted_at.is_(None))
        )
    )
    if found != set(ids):
        raise CoreError(
            "CATEGORY_GOODS_NOT_FOUND", "validation", "部分商品不存在或已删除，请刷新后重选"
        )
    if body.category_id is None:
        conn.execute(delete(membership).where(membership.c.goods_id.in_(ids)))
    else:
        conn.execute(
            insert(membership)
            .values([{"goods_id": id_, "category_id": body.category_id} for id_ in ids])
            .on_conflict_do_update(
                index_elements=["goods_id"],
                set_={"category_id": body.category_id, "updated_at": func.now()},
            )
        )
    audit(
        conn,
        "category_assign",
        "Assigned saved products to category",
        len(ids),
        actor_type="web",
        target_type="category",
        target_ref=str(body.category_id or "none"),
    )
    return {"status": "assigned", "affected_count": str(len(ids))}


def goods_page(conn, query):
    base = (
        select(
            goods.c.id,
            goods.c.goods_id,
            goods.c.title,
            goods.c.current_sales,
            goods.c.current_price,
            goods.c.sales_precision,
            goods.c.last_seen_at,
            membership.c.category_id,
            categories.c.name.label("category_name"),
            targets.c.status.label("monitor_status"),
        )
        .select_from(goods)
        .outerjoin(membership, membership.c.goods_id == goods.c.goods_id)
        .outerjoin(categories, categories.c.id == membership.c.category_id)
        .outerjoin(targets, targets.c.goods_id == goods.c.goods_id)
        .where(goods.c.deleted_at.is_(None))
    )
    if query.category == "none":
        base = base.where(membership.c.category_id.is_(None))
    elif query.category:
        require_category(conn, query.category)
        base = base.where(membership.c.category_id == query.category)
    if query.text:
        escaped = query.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        base = base.where(goods.c.title.ilike("%" + escaped + "%", escape="\\"))
    return paged(
        conn, base, [(goods.c.last_seen_at, False), (goods.c.id, False)], query, "category-goods"
    )


def member_select(category_id):
    return (
        select(goods.c.goods_id)
        .join(membership, membership.c.goods_id == goods.c.goods_id)
        .where(membership.c.category_id == category_id, goods.c.deleted_at.is_(None))
    )


def monitor_preview(conn, category_id):
    category = require_category(conn, category_id)
    members = member_select(category_id).subquery()
    checksum = conn.scalar(
        select(
            func.md5(
                cast(
                    func.coalesce(
                        func.jsonb_agg(aggregate_order_by(members.c.goods_id, members.c.goods_id)),
                        literal([], type_=JSONB),
                    ),
                    Text,
                )
            )
        )
    )
    counts = conn.execute(
        select(
            func.count(),
            func.count(targets.c.id),
            func.count().filter(targets.c.status == "removed"),
        )
        .select_from(members)
        .outerjoin(targets, targets.c.goods_id == members.c.goods_id)
    ).one()
    return {
        "category_id": str(category_id),
        "category_name": category["name"],
        "total_count": str(counts[0]),
        "goods_added": str(counts[0] - counts[1]),
        "already_present": str(counts[1] - counts[2]),
        "removed_count": str(counts[2]),
        "members_digest": digest([str(category_id), checksum]),
    }


def monitor_commit(conn, category_id, expected_digest):
    write_lock(conn)
    result = monitor_preview(conn, category_id)
    if result["members_digest"] != expected_digest:
        raise CoreError("CATEGORY_MEMBERS_CHANGED", "conflict", "分类商品已变化，请重新预览")
    members = member_select(category_id).subquery()
    now = conn.scalar(select(func.clock_timestamp()))
    created = (
        insert(targets)
        .from_select(
            ["goods_id", "add_source", "add_reason", "next_scheduled_slot", "include_shop"],
            select(
                members.c.goods_id,
                literal("category"),
                literal("分类：" + result["category_name"]),
                literal(next_slot(now)),
                literal(True),
            ),
        )
        .on_conflict_do_nothing(index_elements=["goods_id"])
        .returning(targets.c.id)
        .cte()
    )
    added = conn.scalar(select(func.count()).select_from(created))
    active_ids=list(conn.scalars(select(targets.c.goods_id).where(targets.c.goods_id.in_(select(members.c.goods_id)),targets.c.status=='active')))
    from xhs_platform.monitoring.enrollment import associate_shop
    for pid in active_ids:associate_shop(conn,pid,at=now)
    # Same pending-only, on-conflict-do-nothing semantics as queue_cover; no download here.
    cover_ids = select(members.c.goods_id, literal("monitor_cover"), literal("pending")).join(
        targets, and_(targets.c.goods_id == members.c.goods_id, targets.c.status != "removed")
    )
    conn.execute(
        insert(goods_images)
        .from_select(["goods_id", "image_kind", "download_status"], cover_ids)
        .on_conflict_do_nothing(index_elements=["goods_id", "image_kind"])
    )
    audit(
        conn,
        "category_monitor_add",
        "Enrolled current category products without starting observations",
        added,
        actor_type="web",
        target_type="category",
        target_ref=str(category_id),
    )
    return result | {
        "status": "committed",
        "goods_added": str(added),
        "already_present": str(int(result["total_count"]) - int(result["removed_count"]) - added),
    }
