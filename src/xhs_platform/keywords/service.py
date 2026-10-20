"""One transaction for all keyword assets, source hits and task declarations."""

import json
from collections import defaultdict

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.goods_dedup import freeze_policy
from xhs_platform.catalog.store import audit, keyword
from xhs_platform.contracts.core import CoreError, Source, canonical, digest, normalize_keyword
from xhs_platform.db.catalog_schema import keywords, operation_audits, source_hits
from xhs_platform.db.task_schema import shards
from xhs_platform.keywords.models import KeywordPack
from xhs_platform.tasks.service import create_task


def enqueue(conn, body):
    pack = KeywordPack.model_validate(body)
    payload = pack.model_dump(mode="json")
    fingerprint = digest(payload)
    operation = digest(["keyword-pack", pack.idempotency_key])
    # Serializes only duplicate requests; no global queue lock or extra workflow table.
    conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(operation[:15], 16)})
    previous = conn.scalar(
        select(operation_audits.c.summary).where(
            operation_audits.c.operation_type == "keyword_pack_enqueue",
            operation_audits.c.target_ref == operation,
        )
    )
    if previous:
        receipt = json.loads(previous)
        if receipt["digest"] != fingerprint:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        return receipt["response"]
    groups = defaultdict(list)
    rejected = []
    for term in pack.terms:
        if not term.within_scope:
            rejected.append({"text": term.text, "reason": "outside_scope"})
        else:
            groups[normalize_keyword(term.text)].append(term)
    assets = {}
    new_assets = 0
    for normalized, terms in groups.items():
        existing = (
            conn.execute(select(keywords).where(keywords.c.normalized_text == normalized))
            .mappings()
            .first()
        )
        if existing and existing["status"] == "disabled":
            rejected.extend({"text": t.text, "reason": "disabled"} for t in terms)
            continue
        first = terms[0]
        kid = keyword(conn, first.text, first.source.source_type, first.source.source_ref)
        assets[normalized] = kid
        new_assets += int(existing is None)
    names = sorted(assets)
    mapping = []
    new_hits = reused_hits = 0
    for offset in range(0, len(names), 100):
        names_chunk = names[offset : offset + 100]
        items = {}
        for normalized in names_chunk:
            items[normalized] = {
                "keyword_id": assets[normalized],
                "keyword": groups[normalized][0].text,
                "target": pack.target,
                "sort_type": pack.sort_type,
                "qualification_rule": "sales-min-10-v1",
                "max_runtime_seconds": pack.max_runtime_seconds,
                "max_operations": pack.max_operations,
                "max_swipes": pack.max_swipes,
                "collect_suggestions": pack.collect_suggestions,
                "expansion_scope": pack.scope,
            }
        request = {"scope": pack.scope, "pack_digest": fingerprint}
        task_key = digest([operation, offset // 100])
        freeze_policy(conn, "collect_goods", task_key, request, items)
        tid = create_task(
            conn,
            "collect_goods",
            request,
            task_key,
            items,
            request_text=pack.scope,
        )
        rows = {
            r["shard_key"]: str(r["id"])
            for r in conn.execute(select(shards).where(shards.c.task_id == tid)).mappings()
        }
        for normalized in names_chunk:
            kid = assets[normalized]
            mapping.append(
                {
                    "keyword_id": kid,
                    "text": groups[normalized][0].text,
                    "task_id": str(tid),
                    "shard_id": rows[normalized],
                }
            )
            sources = defaultdict(list)
            for term in groups[normalized]:
                sources[(term.source.source_type, term.source.source_ref)].append(term)
            for (kind, ref), terms in sources.items():
                source = Source(source_type=kind, source_ref=ref, keyword_id=kid)
                added = conn.scalar(
                    insert(source_hits)
                    .values(
                        hit_key=source.key("keyword", str(kid), tid),
                        entity_type="keyword",
                        entity_platform_id=str(kid),
                        task_id=tid,
                        hit_at=func.clock_timestamp(),
                        **source.model_dump(),
                        metadata_json={
                            "scope": pack.scope,
                            "originals": [
                                {
                                    "text": t.text,
                                    "parent_keyword_id": t.source.keyword_id,
                                    "metadata": t.metadata,
                                }
                                for t in terms
                            ],
                        },
                    )
                    .on_conflict_do_nothing(index_elements=["hit_key"])
                    .returning(source_hits.c.id)
                )
                new_hits += int(added is not None)
                reused_hits += int(added is None)
    response = {
        "status": "committed",
        "idempotency_key": pack.idempotency_key,
        "input_count": len(pack.terms),
        "queued_count": len(mapping),
        "new_assets": new_assets,
        "reused_assets": len(assets) - new_assets,
        "new_hits": new_hits,
        "reused_hits": reused_hits,
        "rejected": rejected,
        "mapping": mapping,
        "scope": pack.scope,
    }
    audit(
        conn,
        "keyword_pack_enqueue",
        canonical({"digest": fingerprint, "response": response}),
        len(mapping),
        target_type="keyword_pack",
        target_ref=operation,
    )
    return response


def query(conn, after=0, limit=50):
    rows = list(
        conn.execute(
            select(keywords).where(keywords.c.id > after).order_by(keywords.c.id).limit(limit)
        ).mappings()
    )
    return {
        "items": [dict(r) for r in rows],
        "next_cursor": rows[-1]["id"] if len(rows) == limit else None,
    }


def sources(conn, kid, after=0, limit=50):
    if not conn.scalar(select(keywords.c.id).where(keywords.c.id == kid)):
        raise CoreError("KEYWORD_NOT_FOUND", "validation")
    rows = list(
        conn.execute(
            select(source_hits)
            .where(
                source_hits.c.entity_type == "keyword",
                source_hits.c.entity_platform_id == str(kid),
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
