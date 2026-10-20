"""Bounded selections over formal PG facts, with task-local observation values."""

from contextlib import contextmanager
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, union

from xhs_platform.catalog.links import project_links
from xhs_platform.catalog.store import TABLES
from xhs_platform.contracts.core import CoreError, canonical
from xhs_platform.db.catalog_schema import collection_observations as obs
from xhs_platform.db.catalog_schema import notes
from xhs_platform.db.catalog_schema import source_hits as hits
from xhs_platform.db.connection import make_engine
from xhs_platform.db.task_schema import tasks
from xhs_platform.reports.datasets.package import serializable
from xhs_platform.web_query.catalog import CatalogQuery, filtered_query

MAX_MEMBERS = 10000
MAX_BYTES = 100 * 1024 * 1024
IDS = {"goods": "goods_id", "note": "note_id", "shop": "seller_id"}


@contextmanager
def connection(settings):
    engine = make_engine(settings)
    try:
        with (
            engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
            conn.begin(),
        ):
            conn.execute(text("SET TRANSACTION READ ONLY"))
            if conn.scalar(text("SELECT current_database()")) != settings.expected_database:
                raise CoreError("DB_IDENTITY_MISMATCH", "technical")
            yield conn
    finally:
        engine.dispose()


def kind_of(value):
    if value not in IDS:
        raise CoreError("ENTITY_KIND_REQUIRED", "validation")
    return value


def task_rows(conn, kind, task_ids, *, campaign=False):
    member_limit = 100000 if campaign else MAX_MEMBERS
    observation_limit = 1000000 if campaign else 100000
    ids = [UUID(str(i)) for i in task_ids]
    scope = [obs.c.task_id.in_(ids), obs.c.entity_type == kind]
    members = set(
        conn.scalars(
            select(hits.c.entity_platform_id)
            .where(hits.c.task_id.in_(ids), hits.c.entity_type == kind)
            .distinct()
            .limit(member_limit + 1)
        )
    )
    members.update(
        conn.scalars(
            select(obs.c.entity_platform_id).where(*scope).distinct().limit(member_limit + 1)
        )
    )
    if len(members) > member_limit:
        raise CoreError("SELECTION_LIMIT_EXCEEDED", "validation")
    rows = {
        i: {
            IDS[kind]: i,
            "fields": {},
            "raw_text": {},
            "precision": {},
            "field_status": {},
            "observations": 0,
        }
        for i in sorted(members)
    }
    observations = (
        conn.execution_options(stream_results=True)
        .execute(select(obs).where(*scope).order_by(obs.c.observed_at, obs.c.id).limit(observation_limit + 1))
        .mappings()
    )
    size = 0
    for index, item in enumerate(observations):
        size += len(canonical(dict(item)).encode())
        if index >= observation_limit or size > MAX_BYTES:
            raise CoreError("OBSERVATION_LIMIT_EXCEEDED", "validation")
        row = rows[item["entity_platform_id"]]
        if kind == "goods" and item["fields_json"].get("seller_id"):
            sellers = row.setdefault("_seller_ids", [])
            if item["fields_json"]["seller_id"] not in sellers:
                sellers.append(item["fields_json"]["seller_id"])
        row["fields"].update(item["fields_json"])
        for key in item["fields_json"]:
            for output, source in (
                ("raw_text", "raw_text_json"),
                ("precision", "precision_json"),
                ("field_status", "field_status_json"),
            ):
                if key in item[source]:
                    row[output][key] = item[source][key]
                else:
                    row[output].pop(key, None)
        row["observations"] += 1
        row["observed_at"] = item["observed_at"]
        row["task_id"] = str(item["task_id"])
        row["evidence_ref"] = str(item["evidence_ref"]) if item["evidence_ref"] else None
    for row in rows.values():
        row["value_scope"] = "task_observations_only"
        row["detail_available"] = bool(row["fields"].get("note_detail")) if kind == "note" else None
        if kind in ("goods", "shop"):
            if kind == "goods":
                sellers = row.pop("_seller_ids", [])
                row["fields"]["seller_id"] = sellers[0] if len(sellers) == 1 else None
                if len(sellers) > 1:
                    row["identity_conflicts"] = {"seller_id": sellers}
            projected = project_links(kind, row | row["fields"])
            for name in ("goods_url", "shop_url"):
                if name in projected:
                    row["fields"][name] = projected[name]
            row["url_meta"] = projected["url_meta"]
    return list(rows.values())


def catalog_rows(conn, kind, params):
    query = CatalogQuery.model_validate(params.get("filters", {}))
    if query.cursor:
        raise CoreError("USE_SELECTION_OFFSET", "validation")
    table, base = filtered_query(kind, query)
    if params.get("keyword_id"):
        source = select(hits.c.entity_platform_id).where(
            hits.c.entity_type == kind, hits.c.keyword_id == int(params["keyword_id"])
        )
        base = base.where(table.c[IDS[kind]].in_(source))
    task_ids = params.get("task_ids") or ([params["task_id"]] if params.get("task_id") else [])
    if task_ids:
        ids = [UUID(str(i)) for i in task_ids]
        members = union(
            select(hits.c.entity_platform_id).where(
                hits.c.entity_type == kind, hits.c.task_id.in_(ids)
            ),
            select(obs.c.entity_platform_id).where(
                obs.c.entity_type == kind, obs.c.task_id.in_(ids)
            ),
        )
        base = base.where(table.c[IDS[kind]].in_(members))
    column = table.c[query.sort_by]
    order = column.asc() if query.sort_direction == "asc" else column.desc()
    result = (
        conn.execution_options(stream_results=True)
        .execute(base.order_by(order.nulls_last(), table.c.id).limit(MAX_MEMBERS + 1))
        .mappings()
    )
    rows, size = [], 0
    for row in result:
        size += len(canonical(dict(row)).encode())
        if len(rows) >= MAX_MEMBERS or size > MAX_BYTES:
            raise CoreError("SELECTION_LIMIT_EXCEEDED", "validation")
        rows.append(dict(row) | {"value_scope": "current_catalog_at_read_time"})
    return (
        with_note_details(conn, rows)
        if kind == "note"
        else [project_links(kind, row) for row in rows]
    )


def with_note_details(conn, rows):
    """Same projection pointer preference as read_note, batched without goods relations."""
    if not rows:
        return rows
    ids = [row["note_id"] for row in rows]
    pointer_match = (
        obs.c.observation_key == notes.c.current_fields_meta["note_detail"]["key"].astext
    )
    query = (
        select(
            obs.c.entity_platform_id,
            obs.c.observation_key,
            obs.c.fields_json,
            obs.c.observed_at,
            func.row_number()
            .over(
                partition_by=obs.c.entity_platform_id,
                order_by=(
                    pointer_match.desc().nulls_last(),
                    obs.c.observed_at.desc(),
                    obs.c.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .join(notes, notes.c.note_id == obs.c.entity_platform_id)
        .where(
            obs.c.entity_type == "note",
            obs.c.entity_platform_id.in_(ids),
            obs.c.fields_json.has_key("note_detail"),
        )
        .subquery()
    )
    query = select(query).where(query.c.row_number == 1)
    details, size = {}, 0
    for item in conn.execution_options(stream_results=True).execute(query).mappings():
        size += len(canonical(dict(item)).encode())
        if size > MAX_BYTES:
            raise CoreError("SELECTION_LIMIT_EXCEEDED", "validation")
        details[item["entity_platform_id"]] = item
    for row in rows:
        item = details.get(row["note_id"])
        row["note_detail"] = item["fields_json"]["note_detail"] if item else None
        row["detail_available"] = bool(row["note_detail"])
        row["detail_observation_key"] = item["observation_key"] if item else None
        row["detail_observed_at"] = item["observed_at"] if item else None
    return rows


def recent(conn, limit=20):
    if not isinstance(limit, int) or not 1 <= limit <= 50:
        raise CoreError("INVALID_LIMIT", "validation")
    return [
        dict(row)
        for row in conn.execute(
            select(tasks.c.id, tasks.c.task_type, tasks.c.status, tasks.c.created_at)
            .order_by(tasks.c.created_at.desc(), tasks.c.id)
            .limit(limit)
        ).mappings()
    ]


def freeze(service, request, kind, rows, scope):
    selection_id = str(uuid4())
    members = [row[IDS[kind]] for row in rows]
    service.state.write(
        "selections",
        selection_id,
        {
            "database": service.configuration().expected_database,
            "kind": kind,
            "members": members,
            "scope": scope,
        },
    )
    service.bind(request, selection_id=selection_id)
    return selection_id


def selection(service, selection_id):
    value = service.state.read("selections", selection_id)
    if not value or value["database"] != service.configuration().expected_database:
        raise CoreError("SELECTION_NOT_FOUND", "validation")
    return value


def selected_rows(service, conn, value):
    kind, members = value["kind"], value["members"]
    scope = value["scope"]
    if scope.get("task_ids") and scope.get("value_mode") != "catalog":
        rows = task_rows(conn, kind, scope["task_ids"], campaign=bool(scope.get("campaign_id")))
    else:
        table = TABLES[kind]
        rows = [
            dict(row) | {"value_scope": "current_catalog_at_read_time"}
            for row in conn.execute(select(table).where(table.c[IDS[kind]].in_(members))).mappings()
        ]
        if kind == "note":
            rows = with_note_details(conn, rows)
        else:
            rows = [project_links(kind, row) for row in rows]
    by_id = {row[IDS[kind]]: row for row in rows}
    if set(members) - by_id.keys():
        raise CoreError("SELECTION_MEMBER_MISSING", "conflict")
    return [by_id[i] for i in members]


def read(service, request):
    p = request.params
    with connection(service.configuration()) as conn:
        if p.get("view") == "recent":
            return {"tasks": serializable(recent(conn, p.get("limit", 20)))}
        reference = p.get("selection_id")
        if reference:
            if any(p.get(k) for k in ("task_id", "task_ids", "campaign_id", "filters", "keyword_id", "kind")):
                raise CoreError("AMBIGUOUS_SCOPE", "validation")
            frozen = selection(service, reference)
            kind = frozen["kind"]
            rows = selected_rows(service, conn, frozen)
        else:
            scoped_tasks = (
                service.task_ids(request)
                if request.action == "results" or p.get("task_id") or p.get("task_ids") or p.get("campaign_id")
                else None
            )
            found_tasks = (
                dict(
                    conn.execute(
                        select(tasks.c.id, tasks.c.task_type).where(
                            tasks.c.id.in_([UUID(i) for i in scoped_tasks])
                        )
                    ).all()
                )
                if scoped_tasks
                else {}
            )
            task_types = (
                set(
                    conn.scalars(
                        select(tasks.c.task_type).where(
                            tasks.c.id.in_([UUID(i) for i in scoped_tasks])
                        )
                    )
                )
                if scoped_tasks
                else set()
            )
            if scoped_tasks and len(found_tasks) != len(set(scoped_tasks)):
                raise CoreError("TASK_NOT_FOUND", "validation")
            if (
                scoped_tasks
                and request.action == "results"
                and (p.get("filters") or p.get("keyword_id"))
            ):
                raise CoreError("TASK_FILTERS_UNSUPPORTED", "validation")
            if "collect_notes" in task_types and len(task_types) > 1 and not p.get("kind"):
                raise CoreError("ENTITY_KIND_REQUIRED", "validation")
            inferred = "note" if task_types == {"collect_notes"} else "goods"
            kind = kind_of(p.get("kind", inferred))
            rows = (
                task_rows(conn, kind, scoped_tasks, campaign=bool(p.get("campaign_id")))
                if scoped_tasks and request.action == "results"
                else catalog_rows(conn, kind, p | {"task_ids": scoped_tasks})
            )
            reference = freeze(
                service,
                request,
                kind,
                rows,
                {
                    "task_ids": scoped_tasks,
                    **({"campaign_id": p["campaign_id"]} if p.get("campaign_id") else {}),
                    "value_mode": "task" if request.action == "results" else "catalog",
                }
                if scoped_tasks
                else {"filters": p.get("filters", {}), "keyword_id": p.get("keyword_id")},
            )
        offset, limit = p.get("offset", 0), p.get("limit", 50)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise CoreError("INVALID_PAGE", "validation")
        chosen_scope = selection(service, reference)["scope"]
        summaries = []
        if request.action == "results" and chosen_scope.get("task_ids"):
            from xhs_platform.tasks.service import task_info

            for task_id in chosen_scope["task_ids"]:
                info = task_info(conn, UUID(task_id))
                failures = [
                    {"shard_id": str(s["id"]), "status": s["status"], "error": s["last_error"]}
                    for s in info["shards"]
                    if s["last_error"]
                ]
                summaries.append(
                    {
                        "task_id": task_id,
                        "status": info["status"],
                        "task_type": info["task_type"],
                        "total_shards": info["total_shards"],
                        "confirmed_count": sum(s["success_count"] for s in info["shards"]),
                        "new_entities": sum(
                            s["ingest_totals"]["new_entities"] for s in info["shards"]
                        ),
                        "new_hits": sum(s["ingest_totals"]["new_hits"] for s in info["shards"]),
                        "failure_count": len(failures),
                        "failures": failures[:20],
                    }
                )
        return {
            "kind": kind,
            "tasks": serializable(summaries),
            "value_scope": "task_observations_only"
            if chosen_scope.get("task_ids") and chosen_scope.get("value_mode") != "catalog"
            else "current_catalog_at_read_time",
            "selection_id": reference,
            "total_count": len(rows),
            "observation_count": sum(int(row.get("observations", 0)) for row in rows),
            "detail_count": sum(bool(row.get("detail_available")) for row in rows),
            "offset": offset,
            "items": serializable(rows[offset : offset + limit]),
            "next_offset": offset + limit if offset + limit < len(rows) else None,
            "note": "选择冻结成员；valuescope标明任务观测或当前目录。results不补全库详情；query使用当前投影。",
        }
