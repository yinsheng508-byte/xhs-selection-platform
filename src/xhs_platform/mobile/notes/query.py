"""Center-only note detail/source readback. Agent pending packets never enter this query."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import notes, goods, collection_observations, source_hits
from xhs_platform.db.task_schema import tasks
from xhs_platform.web_query.connection import read_connection

router = APIRouter(prefix="/api/v1/catalog/notes", tags=["note-details"])


def read_note(conn, note_id, detail_key=None):
    row = conn.execute(select(notes).where(notes.c.note_id == note_id)).mappings().first()
    if not row:
        raise CoreError("NOTE_NOT_FOUND", "business")
    obs_query = select(collection_observations).where(
        collection_observations.c.entity_type == "note",
        collection_observations.c.entity_platform_id == note_id,
        collection_observations.c.fields_json.has_key("note_detail"),
    )
    if detail_key:
        obs_query = obs_query.where(collection_observations.c.observation_key == detail_key)
    latest = (
        conn.execute(
            obs_query.order_by(
                collection_observations.c.observed_at.desc(), collection_observations.c.id.desc()
            ).limit(1)
        )
        .mappings()
        .first()
    )
    pointer = row["current_fields_meta"].get("note_detail", {}).get("key")
    chosen = latest
    if pointer and not detail_key:
        chosen = (
            conn.execute(obs_query.where(collection_observations.c.observation_key == pointer))
            .mappings()
            .first()
            or latest
        )
    result = {k: (str(v) if k.endswith("_count") and v is not None else v) for k, v in row.items()}
    result.update(
        detail=chosen["fields_json"]["note_detail"] if chosen else None,
        detail_observation_key=chosen["observation_key"] if chosen else None,
        latest_detail_observation_key=latest["observation_key"] if latest else None,
        latest_detail_verified_at=latest["observed_at"] if latest else None,
    )
    from sqlalchemy import inspect

    result["relations"] = []
    if inspect(conn).has_table("note_goods_relations"):
        from .schema import note_goods_relations as rels

        for r in conn.execute(
            select(rels).where(rels.c.note_id == note_id).order_by(rels.c.goods_id).limit(100)
        ).mappings():
            g = conn.execute(
                select(goods.c.seller_id).where(goods.c.goods_id == r["goods_id"])
            ).first()
            result["relations"].append(
                dict(r)
                | {
                    "resolution": "resolved" if g else "identity_reference",
                    "resolved_seller_id": r["seller_id"] or (g.seller_id if g else None),
                }
            )
    hits = conn.execute(
        select(source_hits, tasks.c.request_json)
        .outerjoin(tasks, source_hits.c.task_id == tasks.c.id)
        .where(source_hits.c.entity_type == "note", source_hits.c.entity_platform_id == note_id)
        .order_by(source_hits.c.hit_at.desc())
        .limit(100)
    ).mappings()
    result["sources"] = [
        {k: v for k, v in h.items() if k != "request_json"}
        | {
            "research_context": {
                k: h["request_json"][k]
                for k in ("context_goods_id", "context_seller_id")
                if h.get("request_json") and h["request_json"].get(k)
            }
        }
        for h in hits
    ]
    return result


@router.get("/{note_id}")
def note_detail(
    note_id: str,
    detail_key: str | None = Query(default=None, max_length=256),
    conn=Depends(read_connection),
):
    return read_note(conn, note_id, detail_key)
