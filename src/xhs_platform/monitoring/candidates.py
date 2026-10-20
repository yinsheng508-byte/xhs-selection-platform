"""Read-only preview backed by Core facts and independent monitor targets."""

from sqlalchemy import select

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.db.catalog_schema import goods
from xhs_platform.monitoring.preview import preview_collection, preview_links, summarize
from xhs_platform.monitoring.schema import goods_monitor_targets, shop_monitor_targets


def preview(conn, *, links=None, task_id=None, keyword_id=None, minimum_sales=None, limit=500):
    if bool(links) == bool(task_id or keyword_id):
        raise CoreError("INVALID_PAYLOAD", "validation")
    if links:
        result = preview_links(links)
        ids = [item["platform_id"] for item in result["items"] if item["kind"] == "goods"]
        catalog = {
            row["goods_id"]: row
            for row in conn.execute(
                select(goods.c.goods_id, goods.c.seller_id, goods.c.current_sales)
                .where(goods.c.goods_id.in_(ids))
            ).mappings()
        }
        candidates = []
        for item in result["items"]:
            if item["kind"] == "goods":
                row = catalog.get(item["platform_id"])
                item = item | {
                    "seller_id": row["seller_id"] if row else None,
                    "current_sales": str(row["current_sales"])
                    if row and row["current_sales"] is not None
                    else None,
                }
            candidates.append(item)
        source = {"links": [item["canonical_url"] for item in candidates]}
    else:
        result = preview_collection(
            conn,
            task_id=task_id,
            keyword_id=keyword_id,
            minimum_sales=minimum_sales,
            limit=limit,
        )
        candidates = result["items"]
        source = result["source"]
    goods_ids = [item["platform_id"] for item in candidates if item["kind"] == "goods"]
    shop_ids = [item["platform_id"] for item in candidates if item["kind"] == "shop"]
    suggested = [item.get("seller_id") for item in candidates if item.get("seller_id")]
    existing_goods = set(
        conn.scalars(select(goods_monitor_targets.c.goods_id).where(goods_monitor_targets.c.goods_id.in_(goods_ids)))
    )
    existing_shops = set(
        conn.scalars(
            select(shop_monitor_targets.c.seller_id).where(
                shop_monitor_targets.c.seller_id.in_(shop_ids + suggested)
            )
        )
    )
    result = summarize(candidates, existing_goods, existing_shops)
    result["source"] = source
    result["preview_digest"] = digest({"items": result["items"], "source": source})
    return result
