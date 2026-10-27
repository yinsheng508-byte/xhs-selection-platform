"""Existing Core catalog only. No speculative monitoring schema or platform fetching."""

import re
import os
import subprocess
from datetime import timedelta
from pathlib import Path

from sqlalchemy import and_, exists, or_, select, text
from sqlalchemy.dialects import postgresql

from xhs_platform.contracts.core import CoreError, normalize_keyword
from xhs_platform.db.catalog_schema import (
    collection_observations,
    evidence_files,
    goods,
    keywords,
    notes,
    shops,
    source_hits,
)
from xhs_platform.reports.datasets import QUERY_VERSION, SCHEMA_VERSION
from xhs_platform.reports.datasets.models import ExportRequest, empty_sections
from xhs_platform.reports.datasets.package import serializable
from xhs_platform.reports.datasets.quality import attach_quality


def source_sha():
    release=os.environ.get('XHS_RELEASE_SHA','')
    if re.fullmatch(r'[0-9a-f]{40}',release):return release
    root = Path(__file__).resolve().parents[4]
    try:
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"


class Queries:
    """Record executable pyformat SQL with distinct parameters for each statement."""

    def __init__(self, conn):
        self.conn = conn
        self.statements = []
        self.params = {}

    def execute(self, statement):
        compiled = statement.compile(dialect=postgresql.dialect(paramstyle="pyformat"),
                                     compile_kwargs={"render_postcompile": True})
        prefix = f"q{len(self.statements)}_"
        sql = re.sub(r"%\((\w+)\)s", lambda m: f"%({prefix}{m[1]})s", str(compiled))
        self.params.update({prefix + k: serializable(v) for k, v in compiled.params.items()})
        self.statements.append(sql + ";")
        return self.conn.execute(statement)

    def rows(self, statement):
        return [dict(row) for row in self.execute(statement).mappings()]

    def bounded(self, statement, maximum):
        rows = self.rows(statement.limit(maximum + 1))
        if len(rows) > maximum:
            raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation",
                            suggested_action="Narrow the scope or history window")
        return rows


def read_catalog(conn, request: ExportRequest, cutoff, evidence_root: Path | None = None, monitor=None):
    if request.stage=='published':
        from .published import read_published
        return read_published(conn,request)
    from xhs_platform.reports.runs.contracts import skill_identity
    if request.mode == "full" and monitor is None:
        raise CoreError("DEPENDENCY_NOT_READY", "conflict",
                        message="C3 monitoring queries are not frozen in this baseline",
                        suggested_action="Wait for published C3; catalog-only is diagnostic")
    if request.as_of is not None:
        raise CoreError("UNSUPPORTED_AS_OF", "validation")
    if request.batch_id is not None or request.sheet is not None:
        raise CoreError("UNSUPPORTED_PG_FILTER", "validation",
                       message="Workbook sheet and source batch filters require an input file")
    end = request.history_to or cutoff
    start = request.history_from or end - timedelta(days=request.history_days)
    if start >= end or end > cutoff:
        raise CoreError("INVALID_TIME_RANGE", "validation")
    effective_keyword = request.keyword
    if request.dataset_type == "research-context" and not any((request.keyword,
        request.title_contains, request.task_id, request.goods_ids, request.seller_ids,
        request.sales_min is not None, request.price_max is not None,
        request.discovered_from, request.discovered_to)):
        effective_keyword = request.direction
    q = Queries(conn)
    filters = []
    explicit_ids = bool(request.goods_ids or request.seller_ids)
    if explicit_ids:
        filters.append(or_(goods.c.goods_id.in_(request.goods_ids),
                           goods.c.seller_id.in_(request.seller_ids)))
    if not (explicit_ids and request.dataset_type == "product-analysis"):
        filters.append(goods.c.deleted_at.is_(None))
    if effective_keyword or request.task_id:
        hit = [source_hits.c.entity_type == "goods",
               source_hits.c.entity_platform_id == goods.c.goods_id]
        if effective_keyword:
            keyword_ids = select(keywords.c.id).where(
                keywords.c.normalized_text == normalize_keyword(effective_keyword))
            hit.append(source_hits.c.keyword_id.in_(keyword_ids))
        if request.task_id:
            hit.append(source_hits.c.task_id == request.task_id)
        filters.append(exists(select(source_hits.c.id).where(*hit)))
    if request.title_contains:
        value = request.title_contains.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        filters.append(goods.c.title.ilike("%" + value + "%", escape="\\"))
    if request.sales_min is not None:
        filters.append(goods.c.current_sales >= request.sales_min)
    if request.price_max is not None:
        filters.append(goods.c.current_price <= request.price_max)
    if request.discovered_from:
        filters.append(goods.c.first_seen_at >= request.discovered_from)
    if request.discovered_to:
        filters.append(goods.c.first_seen_at < request.discovered_to)
    selected = []
    cursor = None
    # Stable platform identity keyset; limit+1 detects truncation without preloading the catalog.
    while len(selected) <= request.limit:
        statement = select(goods).where(*filters)
        if cursor is not None:
            statement = statement.where(goods.c.goods_id > cursor)
        rows = q.rows(statement.order_by(goods.c.goods_id).limit(
            min(200, request.limit + 1 - len(selected))))
        if not rows:
            break
        selected.extend(rows)
        cursor = rows[-1]["goods_id"]
    truncated = len(selected) > request.limit
    if truncated and not request.allow_partial:
        raise CoreError("EXPORT_LIMIT_EXCEEDED", "validation")
    selected = selected[:request.limit]
    ids = [row["goods_id"] for row in selected]
    sellers = sorted({r["seller_id"] for r in selected if r["seller_id"]} | set(request.seller_ids))
    shop_filter = shops.c.seller_id.in_(sellers)
    if not (explicit_ids and request.dataset_type == "product-analysis"):
        shop_filter = and_(shop_filter, shops.c.deleted_at.is_(None))
    related_budget = request.related_limit
    def related(statement):
        nonlocal related_budget
        rows = q.bounded(statement, related_budget)
        related_budget -= len(rows)
        return rows
    shop_rows = related(select(shops).where(shop_filter).order_by(shops.c.seller_id))
    sellers = [r["seller_id"] for r in shop_rows]
    note_rows = []
    # Notes are independent keyword evidence. A goods-only identity export must not
    # silently pull unrelated notes or imply a note-to-goods relationship.
    if effective_keyword or request.task_id:
        note_hit = [source_hits.c.entity_type == "note",
                    source_hits.c.entity_platform_id == notes.c.note_id]
        if effective_keyword:
            note_hit.append(source_hits.c.keyword_id.in_(select(keywords.c.id).where(
                keywords.c.normalized_text == normalize_keyword(effective_keyword))))
        if request.task_id:
            note_hit.append(source_hits.c.task_id == request.task_id)
        note_rows = related(select(notes).where(exists(select(source_hits.c.id).where(
            *note_hit))).order_by(notes.c.note_id))
    note_ids = [r["note_id"] for r in note_rows]
    identity_filter = or_(
        and_(collection_observations.c.entity_type == "goods",
             collection_observations.c.entity_platform_id.in_(ids)),
        and_(collection_observations.c.entity_type == "shop",
             collection_observations.c.entity_platform_id.in_(sellers)),
        and_(collection_observations.c.entity_type == "note",
             collection_observations.c.entity_platform_id.in_(note_ids)))
    history = related(select(collection_observations).where(identity_filter,
        collection_observations.c.observed_at >= start,
        collection_observations.c.observed_at < end).order_by(
            collection_observations.c.observed_at, collection_observations.c.id))
    history_keys = {r["observation_key"] for r in history}
    projection_keys = {m["key"] for r in selected + shop_rows + note_rows
                       for m in r["current_fields_meta"].values() if m.get("key")}
    inputs = related(select(collection_observations).where(
        collection_observations.c.observation_key.in_(sorted(projection_keys - history_keys))
    ).order_by(collection_observations.c.observation_key))
    for row in inputs:
        row["outside_requested_window"] = not start <= row["observed_at"] < end
    # Producer internals/capture context are not necessary for Skill inputs.
    allowed = {"id", "observation_key", "entity_type", "entity_platform_id", "observed_at",
               "producer_observed_at", "received_at", "fields_json", "raw_text_json",
               "precision_json", "field_status_json", "collector_type", "parser_version",
               "normalization_version", "task_id", "shard_id", "attempt_id", "evidence_ref",
               "outside_requested_window"}
    history = [{k: v for k, v in row.items() if k in allowed} for row in history]
    inputs = [{k: v for k, v in row.items() if k in allowed} for row in inputs]
    observations = {r["observation_key"]: r for r in history + inputs}
    source_goods = set(ids) | {r["entity_platform_id"] for r in inputs if r["entity_type"] == "goods"}
    source_shops = set(sellers) | {r["entity_platform_id"] for r in inputs if r["entity_type"] == "shop"}
    source_notes = set(note_ids) | {r["entity_platform_id"] for r in inputs if r["entity_type"] == "note"}
    hit_filter = or_(and_(source_hits.c.entity_type == "goods", source_hits.c.entity_platform_id.in_(sorted(source_goods))),
                     and_(source_hits.c.entity_type == "shop", source_hits.c.entity_platform_id.in_(sorted(source_shops))),
                     and_(source_hits.c.entity_type == "note", source_hits.c.entity_platform_id.in_(sorted(source_notes))))
    hits = related(select(source_hits.c.id, source_hits.c.hit_key, source_hits.c.entity_type,
        source_hits.c.entity_platform_id, source_hits.c.source_type, source_hits.c.source_ref,
        source_hits.c.keyword_id, source_hits.c.task_id, source_hits.c.sort_type, source_hits.c.hit_at
    ).where(hit_filter).order_by(source_hits.c.hit_key))
    # Core facts do not persist a direct observation→source-hit FK. Match only the recorded
    # identity/task, retaining ambiguity instead of selecting an arbitrary keyword as truth.
    for observation in history + inputs:
        matching = [h for h in hits if h["entity_type"] == observation["entity_type"] and
                    h["entity_platform_id"] == observation["entity_platform_id"] and
                    h["task_id"] == observation["task_id"]]
        observation["source_hit_keys"] = [h["hit_key"] for h in matching]
        observation["source_resolution"] = (
            "resolved" if len(matching) == 1 else "ambiguous" if matching else "not_recorded")
        observation["source_ref"] = matching[0]["source_ref"] if len(matching) == 1 else None
    keyword_rows = related(select(keywords).where(keywords.c.id.in_(
        sorted({r["keyword_id"] for r in hits if r["keyword_id"]}))).order_by(keywords.c.id))
    evidence_ids = sorted({r["evidence_ref"] for r in history + inputs if r["evidence_ref"]})
    evidence = related(select(evidence_files).where(evidence_files.c.id.in_(evidence_ids)).order_by(
        evidence_files.c.id))
    for row in evidence:
        row["availability"] = "expired" if row["delete_after"] <= cutoff else "not_checked"
        row["hash_verified"] = False
        if row["availability"] != "expired" and evidence_root:
            target = (evidence_root / row["relative_path"]).resolve()
            if not target.is_relative_to(evidence_root.resolve()):
                row["availability"] = "missing"
            elif target.is_file():
                # Presence only; default export never reads potentially sensitive original bytes.
                row["availability"] = "available"
            else:
                row["availability"] = "missing"
    found_ids = {r["goods_id"] for r in related(select(goods.c.goods_id).where(
        goods.c.goods_id.in_(request.goods_ids)).order_by(goods.c.goods_id))} if request.goods_ids else set()
    b = empty_sections()
    b.update(goods=[attach_quality(r, "goods", observations) for r in selected],
             shops=[attach_quality(r, "shop", observations) for r in shop_rows],
             notes=[attach_quality(r, "note", observations) for r in note_rows],
             keywords=keyword_rows, source_hits=hits, collection_observations=history,
             projection_inputs=inputs, evidence=evidence)
    actual = {}
    for name in ("collection_observations", "source_hits", "projection_inputs", "evidence"):
        times = [r.get("observed_at", r.get("hit_at", r.get("captured_at"))) for r in b[name]]
        actual[name] = {"from": min(times) if times else None, "to": max(times) if times else None}
    b.update(data_cutoff_at=cutoff, data_origin="postgresql",
             requested_time_range={"from": start, "to": end}, actual_time_ranges=actual,
             filters=request.model_dump(mode="json") | {"effective_keyword": effective_keyword},
             versions={"C1": "1.0", "C2": "1.0", "C3": None, "C4": SCHEMA_VERSION,
                       "skill": skill_identity()["version"], "query": QUERY_VERSION, "source_sha": source_sha()},
             coverage_gaps=["C3_not_ready", "notes_relation_not_available",
                            "review_count_unsupported", "sales_last_3_months_unsupported"],
             rank_scope={"scope": "selection", "available": False, "reason": "C3_not_ready"},
             truncated=truncated, complete=False,
             unmatched={"goods_ids": sorted(set(request.goods_ids) - found_ids),
                        "seller_ids": sorted(set(request.seller_ids) - set(sellers))},
             not_exported={"goods_ids": sorted(found_ids - set(ids)),
                           "reason": "truncated_or_filtered_selection"},
             query_sql="BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" +
                 "\n".join(q.statements) + "\nCOMMIT;\n", query_params=q.params)
    if monitor is not None:
        monitor.populate(b, request, q, related, cutoff, start, end)
        b["query_sql"] = "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;\n" + "\n".join(q.statements) + "\nCOMMIT;\n"
        b["query_params"] = q.params
    return b


def load_catalog(engine, request, expected_database, evidence_root=None, monitor=None):
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        database, cutoff = conn.execute(text(
            "SELECT current_database(), transaction_timestamp()"
        )).one()
        if database != expected_database:
            raise CoreError("DB_IDENTITY_MISMATCH", "validation")
        return read_catalog(conn, request, cutoff, evidence_root, monitor)
