"""Stable seller identities. Names and vendor identifiers are never identities."""

from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit
from xhs_platform.contracts.core import CoreError, Source, platform_id
from xhs_platform.db.catalog_schema import goods, shops, source_hits, collection_observations
from xhs_platform.mobile.shops.models import ShopScope
from xhs_platform.monitoring.links import parse_link


def link_identity(raw):
    try:
        parsed = urlsplit(raw)
        if parsed.scheme == "xhsdiscover" and parsed.netloc == "shop_detail":
            ids = parse_qs(parsed.query).get("seller_id", [])
            if len(ids) != 1:
                raise CoreError("SHOP_IDENTITY_AMBIGUOUS", "validation")
            return "shop", platform_id(ids[0])
        target = parse_link(raw)
        return target.kind, target.platform_id
    except ValueError:
        raise CoreError("SHOP_LINK_INVALID", "validation") from None


def resolve(conn, *, seller_id=None, goods_id=None, link=None):
    if sum(v is not None for v in (seller_id, goods_id, link)) != 1:
        raise CoreError("SHOP_INPUT_AMBIGUOUS", "validation")
    if link:
        kind, identity = link_identity(link)
        seller_id, goods_id = (identity, None) if kind == "shop" else (None, identity)
    evidence = None
    origin = None
    if goods_id:
        row = conn.execute(select(goods).where(goods.c.goods_id == goods_id)).mappings().first()
        if not row or not row["seller_id"]:
            raise CoreError(
                "SHOP_IDENTITY_UNRESOLVED",
                "business",
                suggested_action="Read the verified product shop entry in the App; do not guess seller_id",
            )
        seller_id = row["seller_id"]
        evidence = row["current_fields_meta"].get("seller_id")
        if evidence and evidence.get("key"):
            origin = (
                conn.execute(
                    select(collection_observations).where(
                        collection_observations.c.observation_key == evidence["key"],
                        collection_observations.c.entity_type == "goods",
                        collection_observations.c.entity_platform_id == goods_id,
                    )
                )
                .mappings()
                .first()
            )
    seller_id = platform_id(seller_id)
    navigation_goods_id = goods_id or conn.scalar(
        select(goods.c.goods_id)
        .where(goods.c.seller_id == seller_id, goods.c.deleted_at.is_(None))
        .order_by(goods.c.last_seen_at.desc(), goods.c.goods_id)
        .limit(1)
    )
    conn.execute(
        insert(shops)
        .values(seller_id=seller_id)
        .on_conflict_do_nothing(index_elements=["seller_id"])
    )
    if goods_id:
        source = Source(source_type="goods_shop", source_ref=goods_id)
        conn.execute(
            insert(source_hits)
            .values(
                hit_key=source.key("shop", seller_id, origin["task_id"] if origin else None),
                task_id=origin["task_id"] if origin else None,
                entity_type="shop",
                entity_platform_id=seller_id,
                **source.model_dump(),
                hit_at=func.clock_timestamp(),
                metadata_json={
                    "identity_method": "catalog_goods_seller",
                    "evidence": evidence,
                    "observation_key": origin["observation_key"] if origin else None,
                    "evidence_ref": str(origin["evidence_ref"])
                    if origin and origin["evidence_ref"]
                    else None,
                    "shard_id": str(origin["shard_id"]) if origin and origin["shard_id"] else None,
                },
            )
            .on_conflict_do_nothing(index_elements=["hit_key"])
        )
    audit(
        conn,
        "shop_resolve",
        "Resolve stable seller identity without shop collection",
        1,
        target_type="shop",
        target_ref=seller_id,
    )
    return ShopScope(
        seller_id=seller_id,
        source_goods_id=navigation_goods_id,
        evidence_ref=str(origin["evidence_ref"]) if origin and origin["evidence_ref"] else None,
    ).model_dump() | {
        "identity_method": "catalog_goods_seller" if goods_id else "explicit_seller",
        "evidence": evidence,
        "collection_started": False,
    }
