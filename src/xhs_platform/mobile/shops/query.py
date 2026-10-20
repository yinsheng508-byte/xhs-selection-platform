from sqlalchemy import func, select

from xhs_platform.catalog.links import project_links
from xhs_platform.db.catalog_schema import goods, source_hits


def sources(conn, kind, platform_id, after=0, limit=50):
    rows = list(
        conn.execute(
            select(source_hits)
            .where(
                source_hits.c.entity_type == kind,
                source_hits.c.entity_platform_id == platform_id,
                source_hits.c.id > after,
            )
            .order_by(source_hits.c.id)
            .limit(limit)
        ).mappings()
    )
    return {
        "items": [dict(r) for r in rows],
        "next_cursor": rows[-1]["id"] if len(rows) == limit else None,
    }


def collection_goods(conn, seller_id, after="", limit=50):
    pairs = (
        select(
            source_hits.c.entity_platform_id.label("goods_id"),
            func.min(source_hits.c.hit_at).label("first_discovered_in_shop_at"),
            func.count().label("source_hit_count"),
        )
        .where(
            source_hits.c.entity_type == "goods",
            source_hits.c.source_type == "shop_collection",
            source_hits.c.source_ref == seller_id,
            source_hits.c.entity_platform_id > after,
        )
        .group_by(source_hits.c.entity_platform_id)
        .subquery()
    )
    rows = list(
        conn.execute(
            select(
                pairs,
                goods.c.title,
                goods.c.seller_id.label("current_seller_id"),
                goods.c.qualification_status,
            )
            .join(goods, goods.c.goods_id == pairs.c.goods_id)
            .order_by(pairs.c.goods_id)
            .limit(limit)
        ).mappings()
    )
    return {
        "seller_id": seller_id,
        "items": [
            project_links("goods", dict(r) | {"seller_id": r["current_seller_id"]}) for r in rows
        ],
        "next_cursor": rows[-1]["goods_id"] if len(rows) == limit else None,
    }
