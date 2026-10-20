"""Relations share the observation transaction; no discovery/monitoring side effects."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError, Source, digest
from xhs_platform.db.catalog_schema import goods, source_hits

from .schema import note_goods_relations as relations


def hit(conn, relation, kind, identity, *, via):
    source = Source(
        source_type="note_relation",
        source_ref=relation["note_id"],
        keyword_id=relation["keyword_id"],
    )
    return (
        conn.scalar(
            insert(source_hits)
            .values(
                hit_key=source.key(kind, identity, relation["task_id"]),
                entity_type=kind,
                entity_platform_id=identity,
                task_id=relation["task_id"],
                hit_at=relation["observed_at"],
                **source.model_dump(),
                metadata_json={
                    "via": via,
                    "relation_type": relation["relation_type"],
                    "observation_key": relation["observation_key"],
                    "evidence_ref": str(relation["evidence_ref"])
                    if relation["evidence_ref"]
                    else None,
                },
            )
            .on_conflict_do_nothing(index_elements=["hit_key"])
            .returning(source_hits.c.id)
        )
        is not None
    )


def resolve(conn, relation):
    from xhs_platform.catalog.store import entity

    row = (
        conn.execute(select(goods).where(goods.c.goods_id == relation["goods_id"]))
        .mappings()
        .first()
    )
    seller = relation["seller_id"] or (row["seller_id"] if row else None)
    if (
        row
        and row["seller_id"]
        and relation["seller_id"]
        and row["seller_id"] != relation["seller_id"]
    ):
        raise CoreError("NOTE_RELATION_SELLER_MISMATCH", "validation")
    hits = 0
    if row:
        hits += hit(conn, relation, "goods", row["goods_id"], via="explicit_note_goods_relation")
    if seller:
        entity(conn, "shop", seller, relation["observed_at"])
        hits += hit(
            conn,
            relation,
            "shop",
            seller,
            via="direct_card_seller" if relation["seller_id"] else "known_goods_seller",
        )
    return hits


def persist(conn, observation, task_id):
    detail = observation.fields.get("note_detail")
    if not detail:
        return 0
    hits = 0
    for r in detail["goods_relations"]:
        relation = {
            "relation_key": digest(
                [observation.entity_platform_id, r["goods_id"], r["relation_type"]]
            ),
            "note_id": observation.entity_platform_id,
            "goods_id": r["goods_id"],
            "seller_id": r["seller_id"],
            "relation_type": r["relation_type"],
            "source_field": r["source_field"],
            "source_url": r["source_url"],
            "observation_key": observation.observation_key,
            "evidence_ref": observation.evidence_ref,
            "task_id": task_id,
            "keyword_id": observation.source.keyword_id,
            "observed_at": datetime.fromisoformat(detail["source_observed_at"]),
        }
        conn.execute(
            insert(relations)
            .values(**relation)
            .on_conflict_do_nothing(index_elements=["relation_key"])
        )
        hits += resolve(conn, relation)
    return hits


def reconcile_goods(conn, goods_id):
    hits = 0
    for row in conn.execute(select(relations).where(relations.c.goods_id == goods_id)).mappings():
        hits += resolve(conn, row)
    return hits
