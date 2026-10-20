"""Comment projections and coverage are derived inside the existing receipt transaction."""

from collections import defaultdict
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import collection_observations
from xhs_platform.db.task_schema import tasks

from .schema import comments, targets


def scope_tasks(conn, task_id):
    result, current = [], UUID(str(task_id))
    while current:
        if current in result or len(result) >= 32:
            raise CoreError("COMMENT_SCOPE_INVALID", "validation")
        result.append(current)
        request = conn.scalar(select(tasks.c.request_json).where(tasks.c.id == current))
        if request is None:
            raise CoreError("COMMENT_SCOPE_INVALID", "validation")
        parent = request.get("resume_from_task_id")
        current = UUID(parent) if parent else None
    return result


def page_history(conn, task_id, note_id=None):
    query = select(collection_observations).where(
        collection_observations.c.task_id.in_(scope_tasks(conn, task_id)),
        collection_observations.c.entity_type == "note",
        collection_observations.c.fields_json.has_key("note_comment_page"),
    )
    if note_id is not None:
        query = query.where(collection_observations.c.entity_platform_id == note_id)
    return list(
        conn.execute(
            query.order_by(
                collection_observations.c.observed_at, collection_observations.c.observation_key
            )
        ).mappings()
    )


def merge_row(old, new):
    value = dict(old or {})
    for key, item in new.items():
        if item is None:
            continue
        if key in ("precision", "raw_text"):
            prior = dict(value.get(key, {}))
            prior.update({k: v for k, v in item.items() if v != "missing" or k not in prior})
            value[key] = prior
        elif (
            key == "body_completeness"
            and value.get("body_text") is not None
            and new.get("body_text") is None
        ):
            continue
        else:
            value[key] = item
    return value


def rows_from_history(history):
    result = {}
    for obs in history:
        for value in obs["fields_json"]["note_comment_page"]["rows"]:
            key = (value["note_id"], value["comment_id"])
            existing = result.get(key)
            if existing and existing["root_comment_id"] != value["root_comment_id"]:
                raise CoreError("COMMENT_ROOT_CONFLICT", "validation")
            merged = merge_row(existing, value)
            refs = dict((existing or {}).get("field_observations", {}))
            for field, item in value.items():
                if item is not None and not (
                    field == "body_completeness"
                    and value.get("body_text") is None
                    and merged.get("body_text") is not None
                ):
                    refs[field] = {
                        "observation_key": obs["observation_key"],
                        "observed_at": obs["observed_at"].isoformat(),
                        "evidence_ref": str(obs["evidence_ref"])
                        if obs.get("evidence_ref")
                        else None,
                    }
            merged["field_observations"] = refs
            body_ref = refs.get(
                "body_text",
                {
                    "observation_key": obs["observation_key"],
                    "observed_at": obs["observed_at"].isoformat(),
                },
            )
            merged["observation_key"] = body_ref["observation_key"]
            merged["observed_at"] = body_ref["observed_at"]
            result[key] = merged
    return result


def _page_groups(history):
    groups = defaultdict(dict)
    for obs in history:
        page = obs["fields_json"]["note_comment_page"]
        key = page["transport_page_key"]
        index = page["chunk_index"]
        prior = groups[key].get(index)
        if prior and prior["page"] != page:
            raise CoreError("COMMENT_PAGE_CONFLICT", "validation")
        groups[key][index] = {"page": page, "at": obs["observed_at"], "key": obs["observation_key"]}
    result = []
    for chunks in groups.values():
        values = list(chunks.values())
        page = values[0]["page"]
        expected = page["chunk_count"]
        shared = (
            "note_id",
            "kind",
            "root_comment_id",
            "chunk_count",
            "request_cursor",
            "next_cursor",
            "has_more",
        )
        if any(any(v["page"][k] != page[k] for k in shared) for v in values):
            raise CoreError("COMMENT_PAGE_CONFLICT", "validation")
        result.append(
            {
                **page,
                "complete": len(chunks) == expected
                and set(chunks) == set(range(expected))
                and all(v["page"]["parse_complete"] for v in values),
                "marker": max((v["at"], v["key"]) for v in values),
            }
        )
    return sorted(result, key=lambda p: p["marker"])


def _ended(pages, start=None):
    by_cursor = {p["request_cursor"]: p for p in pages}
    cursor, visited = start, set()
    while cursor not in visited:
        visited.add(cursor)
        page = by_cursor.get(cursor)
        if not page or not page["complete"]:
            return False
        if page["has_more"] is False:
            return True
        if page["has_more"] is not True or not page["next_cursor"]:
            return False
        cursor = page["next_cursor"]
    return False


def coverage(history, payload):
    rows = rows_from_history(history)
    values = list(rows.values())
    all_groups = _page_groups(history)
    latest = {}
    for page in all_groups:
        latest[(page["kind"], page["root_comment_id"], page["request_cursor"])] = page
    groups = list(latest.values())
    root_pages = [p for p in groups if p["kind"] in ("roots", "preload")]
    roots = [r for r in values if r["root_comment_id"] == r["comment_id"]]
    replies = [r for r in values if r["root_comment_id"] != r["comment_id"]]
    root_end = _ended(root_pages)
    open_roots = []
    for root in roots:
        nested = [r for r in replies if r["root_comment_id"] == root["comment_id"]]
        count = root.get("replies_count")
        inline_complete = (
            root.get("precision", {}).get("replies_count") == "exact"
            and count is not None
            and len(nested) >= int(count)
        )
        reply_pages = [
            p
            for p in groups
            if p["kind"] == "replies" and p["root_comment_id"] == root["comment_id"]
        ]
        if not inline_complete and not _ended(reply_pages, root.get("replies_cursor")):
            open_roots.append(root["comment_id"])
    known_roots = {r["comment_id"] for r in roots}
    orphan_replies = sum(r["root_comment_id"] not in known_roots for r in replies)
    content_gaps = sum(r.get("body_completeness") != "complete" for r in values)
    incomplete = sum(not p["complete"] for p in groups)
    exhausted = bool(
        root_end and not open_roots and not content_gaps and not incomplete and not orphan_replies
    )
    sampled = bool(
        payload.get("mode") == "keyword"
        and not content_gaps
        and not orphan_replies
        and not incomplete
        and (root_end or len(roots) >= payload.get("root_limit", 50))
        and (not open_roots or len(replies) >= payload.get("reply_limit", 50))
    )
    reported = next(
        (p["reported_total"] for p in reversed(groups) if p.get("reported_total") is not None), None
    )
    return {
        "root_count": len(roots),
        "reply_count": len(replies),
        "root_end": root_end,
        "open_reply_roots": open_roots,
        "content_gaps": content_gaps,
        "orphan_replies": orphan_replies,
        "incomplete_pages": incomplete,
        "accessible_exhausted": exhausted,
        "sample_limit_reached": sampled and not exhausted,
        "configured_finished": exhausted or sampled,
        "reported_total": reported,
        "count_difference": int(reported) - len(values) if reported is not None else None,
    }


def persist(conn, observation, task_id):
    page = observation.fields.get("note_comment_page")
    if not page:
        return
    target = (
        conn.execute(
            select(targets)
            .where(
                targets.c.task_id == task_id, targets.c.note_id == observation.entity_platform_id
            )
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if not target or target["status"] == "excluded":
        raise CoreError("COMMENT_TARGET_NOT_IN_PLAN", "validation")
    at = observation.observed_at
    for value in page["rows"]:
        key = {"note_id": value["note_id"], "comment_id": value["comment_id"]}
        conn.execute(
            insert(comments)
            .values(
                **key,
                root_comment_id=value["root_comment_id"],
                fields_json={},
                fields_meta={},
                first_seen_at=at,
                last_seen_at=at,
            )
            .on_conflict_do_nothing(index_elements=["note_id", "comment_id"])
        )
        old = (
            conn.execute(
                select(comments)
                .where(
                    comments.c.note_id == value["note_id"],
                    comments.c.comment_id == value["comment_id"],
                )
                .with_for_update()
            )
            .mappings()
            .one()
        )
        if old["root_comment_id"] != value["root_comment_id"]:
            raise CoreError("COMMENT_ROOT_CONFLICT", "validation")
        merged = dict(old["fields_json"])
        meta = dict(old["fields_meta"])
        marker = [at.isoformat(), observation.observation_key]
        for field, item in value.items():
            if item is None or marker < meta.get(field, ["", ""]):
                continue
            if (
                field == "body_completeness"
                and merged.get("body_text")
                and value.get("body_text") is None
            ):
                continue
            merged = merge_row(merged, {field: item})
            meta[field] = marker
        conn.execute(
            update(comments)
            .where(
                comments.c.note_id == value["note_id"], comments.c.comment_id == value["comment_id"]
            )
            .values(
                fields_json=merged,
                fields_meta=meta,
                first_seen_at=min(at, old["first_seen_at"]),
                last_seen_at=max(at, old["last_seen_at"]),
            )
        )
    refresh(conn, task_id, observation.entity_platform_id)


def refresh(conn, task_id, note_id):
    payload = conn.scalar(select(tasks.c.request_json).where(tasks.c.id == task_id))
    history = page_history(conn, task_id, note_id)
    result = coverage(history, payload) if history else {}
    conn.execute(
        update(targets)
        .where(targets.c.task_id == task_id, targets.c.note_id == note_id)
        .values(
            coverage_json=result,
            status="completed"
            if result.get("configured_finished")
            else "running"
            if history
            else "pending",
        )
    )
    return result


def confirmed(conn, task_id):
    return list(
        conn.scalars(
            select(targets.c.note_id).where(
                targets.c.task_id == task_id, targets.c.status == "completed"
            )
        )
    )
