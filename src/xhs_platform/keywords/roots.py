from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import audit
from xhs_platform.contracts.core import (
    Contract,
    CoreError,
    Identity,
    Source,
    digest,
    normalize_keyword,
)
from xhs_platform.db.catalog_schema import keywords
from xhs_platform.keywords.models import KeywordPack
from xhs_platform.keywords.schema import keyword_roots as roots
from xhs_platform.keywords.service import enqueue


class RootInput(Contract):
    root_text: Identity
    source: Source
    suggested_combinations: list[Identity] = Field(default_factory=list, max_length=100)


class Combination(Contract):
    idempotency_key: Identity
    scope: Identity
    suffixes: list[Identity] = Field(min_length=1, max_length=2000)
    target: int = Field(default=200, ge=1, le=10000)


def save(conn, body):
    body = RootInput.model_validate(body)
    if body.source.source_type not in ("user_input", "ai_report", "keyword_search"):
        raise CoreError("ROOT_SOURCE_INVALID", "validation")
    if body.source.source_type == "keyword_search":
        kid = body.source.keyword_id
        if not kid or not conn.scalar(select(keywords.c.id).where(keywords.c.id == kid)):
            raise CoreError("KEYWORD_NOT_FOUND", "validation")
        if body.source.source_ref != str(kid):
            raise CoreError("ROOT_SOURCE_MISMATCH", "validation")
    source = body.source.model_dump(mode="json")
    normalized = normalize_keyword(body.root_text)
    conn.execute(
        insert(roots)
        .values(
            root_text=body.root_text,
            normalized_root=normalized,
            source_type=body.source.source_type,
            source_ref=body.source.source_ref,
            sources_json=[source],
            suggested_combinations=body.suggested_combinations,
        )
        .on_conflict_do_nothing(index_elements=["normalized_root"])
    )
    row = (
        conn.execute(select(roots).where(roots.c.normalized_root == normalized).with_for_update())
        .mappings()
        .one()
    )
    sources = list(row["sources_json"])
    if source not in sources:
        if len(sources) >= 100:
            raise CoreError("ROOT_SOURCE_LIMIT", "validation")
        sources.append(source)
    suggested = list(dict.fromkeys(row["suggested_combinations"] + body.suggested_combinations))
    if len(suggested) > 100:
        raise CoreError("ROOT_COMBINATION_LIMIT", "validation")
    conn.execute(
        update(roots)
        .where(roots.c.id == row["id"])
        .values(sources_json=sources, suggested_combinations=suggested)
    )
    audit(
        conn,
        "root_save",
        "Save keyword root and source",
        1,
        target_type="keyword_root",
        target_ref=str(row["id"]),
    )
    return get(conn, row["id"])


def get(conn, root_id):
    row = conn.execute(select(roots).where(roots.c.id == root_id)).mappings().first()
    if row is None:
        raise CoreError("ROOT_NOT_FOUND", "validation")
    return dict(row)


def query(conn, after=0, limit=50):
    rows = list(
        conn.execute(
            select(roots).where(roots.c.id > after).order_by(roots.c.id).limit(limit)
        ).mappings()
    )
    return {
        "items": [dict(r) for r in rows],
        "next_cursor": rows[-1]["id"] if len(rows) == limit else None,
    }


def set_status(conn, root_id, status):
    get(conn, root_id)
    conn.execute(update(roots).where(roots.c.id == root_id).values(status=status))
    audit(
        conn,
        "root_status",
        "Explicit root status change",
        1,
        target_type="keyword_root",
        target_ref=str(root_id),
    )
    return get(conn, root_id)


def combine(conn, root_id, body):
    body = Combination.model_validate(body)
    root = get(conn, root_id)
    if root["status"] != "active":
        raise CoreError("ROOT_DISABLED")
    terms = [
        {
            "text": root["root_text"] + suffix,
            "source": {"source_type": "keyword_root", "source_ref": str(root_id)},
            "metadata": {"root_text": root["root_text"], "suffix": suffix},
        }
        for suffix in body.suffixes
    ]
    result = enqueue(
        conn,
        KeywordPack(
            idempotency_key=body.idempotency_key,
            scope=body.scope,
            terms=terms,
            target=body.target,
            max_keywords=len(terms),
        ),
    )
    # Successful replay reads the original receipt without pretending the root was just used again.
    operation = digest(["keyword-pack", body.idempotency_key])
    from xhs_platform.db.catalog_schema import operation_audits

    used_at = conn.scalar(
        select(operation_audits.c.created_at).where(
            operation_audits.c.operation_type == "keyword_pack_enqueue",
            operation_audits.c.target_ref == operation,
        )
    )
    if result["queued_count"]:
        conn.execute(
            update(roots)
            .where(roots.c.id == root_id)
            .values(last_used_at=func.greatest(roots.c.last_used_at, used_at))
        )
    return result
