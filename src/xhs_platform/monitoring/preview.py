"""Bounded, read-only monitor candidate selection."""

from dataclasses import asdict
from uuid import UUID

from sqlalchemy import and_, select

from xhs_platform.catalog.links import goods_url
from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.db.catalog_schema import goods, source_hits
from xhs_platform.monitoring.links import parse_link

MAX_PREVIEW = 500


def preview_links(links: list[str], existing_goods=(), existing_shops=()):
    if not links or len(links) > MAX_PREVIEW:
        raise CoreError("INVALID_PAYLOAD", "validation")
    candidates = {}
    for raw in links:
        target = parse_link(raw)
        candidates[(target.kind, target.platform_id)] = asdict(target)
    return summarize(list(candidates.values()), existing_goods, existing_shops)


def preview_collection(
    conn,
    *,
    task_id: UUID | None = None,
    keyword_id: int | None = None,
    minimum_sales: int | None = None,
    limit: int = MAX_PREVIEW,
    existing_goods=(),
    existing_shops=(),
):
    if not (task_id or keyword_id) or not 1 <= limit <= MAX_PREVIEW:
        raise CoreError("INVALID_PAYLOAD", "validation")
    if minimum_sales is not None and minimum_sales < 0:
        raise CoreError("INVALID_PAYLOAD", "validation")
    query = (
        select(goods.c.goods_id, goods.c.goods_url, goods.c.seller_id, goods.c.current_sales)
        .join(
            source_hits,
            and_(
                source_hits.c.entity_type == "goods",
                source_hits.c.entity_platform_id == goods.c.goods_id,
            ),
        )
        .where(goods.c.deleted_at.is_(None))
        .distinct()
        .order_by(goods.c.goods_id)
        .limit(limit + 1)
    )
    if task_id:
        query = query.where(source_hits.c.task_id == task_id)
    if keyword_id:
        query = query.where(source_hits.c.keyword_id == keyword_id)
    if minimum_sales is not None:
        query = query.where(goods.c.current_sales >= minimum_sales)
    rows = conn.execute(query).mappings().all()
    if len(rows) > limit:
        raise CoreError("MONITOR_PREVIEW_TOO_LARGE", "validation")
    candidates = [
        {
            "kind": "goods",
            "platform_id": row["goods_id"],
            "canonical_url": goods_url(row["goods_id"]),
            "seller_id": row["seller_id"],
            "current_sales": str(row["current_sales"]) if row["current_sales"] is not None else None,
        }
        for row in rows
    ]
    result = summarize(candidates, existing_goods, existing_shops)
    result["source"] = {
        "task_id": str(task_id) if task_id else None,
        "keyword_id": keyword_id,
        "minimum_sales": minimum_sales,
    }
    result["preview_digest"] = digest({"items": result["items"], "source": result["source"]})
    return result


def summarize(candidates, existing_goods=(), existing_shops=()):
    existing_goods, existing_shops = set(existing_goods), set(existing_shops)
    unique = {(item["kind"], item["platform_id"]): item for item in candidates}
    items = [unique[key] for key in sorted(unique)]
    goods_items = [item for item in items if item["kind"] == "goods"]
    shops_items = [item for item in items if item["kind"] == "shop"]
    seller_ids = {item.get("seller_id") for item in goods_items if item.get("seller_id")}
    return {
        "items": items,
        "total": len(items),
        "new_goods": sum(item["platform_id"] not in existing_goods for item in goods_items),
        "existing_goods": sum(item["platform_id"] in existing_goods for item in goods_items),
        "new_shops": sum(item["platform_id"] not in existing_shops for item in shops_items),
        "existing_shops": sum(item["platform_id"] in existing_shops for item in shops_items),
        "suggested_shops": sorted(seller_ids - existing_shops),
        "missing_seller": sum(not item.get("seller_id") for item in goods_items),
        "preview_digest": digest(items),
    }
