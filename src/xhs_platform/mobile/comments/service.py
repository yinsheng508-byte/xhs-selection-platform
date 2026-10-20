"""One Core task, an immutable note plan, and existing fenced lifecycle controls."""

from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import keyword
from xhs_platform.contracts.core import Contract, CoreError, Identity, digest
from xhs_platform.db.catalog_schema import source_hits
from xhs_platform.db.task_schema import shards, tasks
from xhs_platform.tasks.service import create_task, fence, lock_shard

from .persistence import confirmed, refresh
from .schema import targets


class CommentRequest(Contract):
    mode: str = "single"
    note_id: Identity | None = None
    note_url: str | None = Field(default=None, max_length=4096)
    keyword: Identity | None = None
    source_task_id: UUID | None = None
    question: str = Field(default="用户在关心什么，有哪些未满足需求？", max_length=4096)
    scope: str = "broad"
    top: int = Field(default=20, ge=1, le=1000, strict=True)
    candidate_target: int = Field(default=100, ge=1, le=1000, strict=True)
    priority_count: int = Field(default=20, ge=1, le=1000, strict=True)
    root_limit: int = Field(default=50, ge=1, le=1000, strict=True)
    reply_limit: int = Field(default=50, ge=0, le=1000, strict=True)
    max_runtime_seconds: int = Field(default=3600, ge=1, le=3600, strict=True)
    discovery_seconds: int = Field(default=120, ge=5, le=600, strict=True)
    per_note_seconds: int = Field(default=180, ge=5, le=3600, strict=True)
    no_request_seconds: int = Field(default=30, ge=3, le=180, strict=True)
    max_operations: int = Field(default=2000, ge=1, le=100000, strict=True)
    max_swipes: int = Field(default=1000, ge=0, le=100000, strict=True)
    resume_from_task_id: UUID | None = None

    @model_validator(mode="after")
    def valid(self):
        if self.mode not in ("single", "keyword") or self.scope not in ("broad", "top"):
            raise ValueError("Explicit comment mode and scope required")
        if self.mode == "single" and (not (self.note_id or self.note_url) or self.keyword):
            raise ValueError("Single mode requires a note target only")
        if self.mode == "keyword" and (not self.keyword or self.note_id or self.note_url):
            raise ValueError("Keyword mode requires one keyword only")
        if self.max_swipes > self.max_operations:
            raise ValueError("Swipe budget exceeds operations")
        if self.note_url:
            p = urlsplit(self.note_url)
            if (
                p.scheme not in ("https", "http")
                or p.hostname
                not in ("www.xiaohongshu.com", "xiaohongshu.com", "xhslink.com", "www.xhslink.com")
                or p.username
                or p.password
            ):
                raise ValueError("Public Xiaohongshu note URL required")
            if p.hostname.endswith("xiaohongshu.com"):
                parts = p.path.strip("/").split("/")
                if len(parts) < 2 or parts[-2] not in ("explore", "item"):
                    raise ValueError("Note identity URL required")
                if self.note_id and self.note_id != parts[-1]:
                    raise ValueError("Conflicting note identity")
                self.note_id = parts[-1]
            self.note_url = urlunsplit((p.scheme, p.netloc, p.path, "", ""))
        return self


def create(conn, request, key):
    request = CommentRequest.model_validate(request)
    payload = request.model_dump(mode="json", exclude_none=True)
    if request.keyword:
        payload["keyword_id"] = keyword(conn, request.keyword)
        payload["sort_type"] = "general"
    if request.resume_from_task_id:
        prior = (
            conn.execute(select(tasks).where(tasks.c.id == request.resume_from_task_id))
            .mappings()
            .first()
        )
        if not prior or prior["task_type"] != "collect_note_comments":
            raise CoreError("COMMENT_SCOPE_INVALID", "validation")
        if request.mode == "keyword":
            source_id = prior["request_json"].get("source_task_id") or str(prior["id"])
            if payload.get("source_task_id") and payload["source_task_id"] != source_id:
                raise CoreError("COMMENT_SCOPE_INVALID", "validation")
            payload["source_task_id"] = source_id
        for name in (
            "candidate_target",
            "priority_count",
            "mode",
            "note_id",
            "keyword",
            "scope",
            "top",
            "root_limit",
            "reply_limit",
        ):
            if prior["request_json"].get(name) != payload.get(name):
                raise CoreError("COMMENT_SCOPE_INVALID", "validation")
    return create_task(
        conn,
        "collect_note_comments",
        payload,
        key,
        {"comments": payload},
        request_text=request.question,
    )


class Selection(Contract):
    note_id: Identity
    reason: str = Field(default="explicit_target", max_length=1024)
    likes_count: str | None = None
    likes_precision: str = "missing"
    include: bool = True


def freeze_plan(conn, shard_id, agent_id, token, expected_revision, choices):
    task, shard = lock_shard(conn, shard_id)
    fence(conn, task, shard, agent_id, token)
    if task["task_type"] != "collect_note_comments" or shard["status"] != "running":
        raise CoreError("TASK_NOT_WRITABLE")
    selections = [Selection.model_validate(x).model_dump(mode="json") for x in choices]
    if not 1 <= len(selections) <= 1000 or len({x["note_id"] for x in selections}) != len(
        selections
    ):
        raise CoreError("COMMENT_PLAN_INVALID", "validation")
    parent_id = shard["payload_json"].get("resume_from_task_id")
    if parent_id:
        previous = list(
            conn.scalars(
                select(targets.c.selection_json)
                .where(targets.c.task_id == UUID(parent_id))
                .order_by(targets.c.position)
            )
        )
        if previous and digest(previous) != digest(selections):
            raise CoreError("COMMENT_RESUME_PLAN_CHANGED", "validation")
    plan_hash = digest(selections)
    state = dict(shard["checkpoint_json"])
    handler = dict(state.get("handler_state", {}))
    old = handler.get("comment_plan")
    if old:
        if old["hash"] != plan_hash:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        return {
            "plan_hash": plan_hash,
            "checkpoint_revision": shard["checkpoint_revision"],
            "target_count": old["target_count"],
        }
    if expected_revision != shard["checkpoint_revision"]:
        raise CoreError("CHECKPOINT_CONFLICT")
    payload = shard["payload_json"]
    if payload["mode"] == "single":
        if (
            len(selections) != 1
            or not selections[0]["include"]
            or (payload.get("note_id") and selections[0]["note_id"] != payload["note_id"])
        ):
            raise CoreError("COMMENT_PLAN_INVALID", "validation")
    else:
        sources = [task["id"]]
        if payload.get("source_task_id"):
            sources.append(UUID(payload["source_task_id"]))
        known = set(
            conn.scalars(
                select(source_hits.c.entity_platform_id).where(
                    source_hits.c.task_id.in_(sources),
                    source_hits.c.entity_type == "note",
                    source_hits.c.keyword_id == payload["keyword_id"],
                )
            )
        )
        if {x["note_id"] for x in selections} != known:
            raise CoreError("COMMENT_PLAN_SCOPE_INCOMPLETE", "validation")
        included = [x for x in selections if x["include"]]
        expected = len(known) if payload["scope"] == "broad" else min(payload["top"], len(known))
        if len(included) != expected:
            raise CoreError("COMMENT_PLAN_INVALID", "validation")
        from .ranking import rank

        expected_order = rank(candidates(conn, task["id"])["items"], payload)
        if not parent_id and selections != expected_order:
            raise CoreError("COMMENT_PLAN_RANK_CHANGED", "validation")
    for position, value in enumerate(selections):
        conn.execute(
            insert(targets).values(
                task_id=task["id"],
                note_id=value["note_id"],
                position=position,
                selection_json=value,
                status="pending" if value["include"] else "excluded",
            )
        )
    count = sum(x["include"] for x in selections)
    handler["comment_plan"] = {"hash": plan_hash, "target_count": count}
    state["handler_state"] = handler
    conn.execute(
        update(shards)
        .where(shards.c.id == shard_id)
        .values(checkpoint_json=state, checkpoint_revision=expected_revision + 1)
    )
    if payload.get("resume_from_task_id"):
        for value in selections:
            if value["include"]:
                refresh(conn, task["id"], value["note_id"])
    inherited = confirmed(conn, task["id"])
    if inherited:
        state["confirmed_ids"] = sorted(inherited)
        state["confirmed_counts"] = {"success": len(inherited), "failure": 0, "skip": 0}
        conn.execute(
            update(shards)
            .where(shards.c.id == shard_id)
            .values(checkpoint_json=state, success_count=len(inherited))
        )
    return {
        "plan_hash": plan_hash,
        "target_count": count,
        "checkpoint_revision": expected_revision + 1,
    }


def summary(conn, task_id):
    rows = [
        dict(r)
        for r in conn.execute(
            select(targets).where(targets.c.task_id == task_id).order_by(targets.c.position)
        ).mappings()
    ]
    planned = [r for r in rows if r["status"] != "excluded"]
    request = conn.scalar(select(tasks.c.request_json).where(tasks.c.id == task_id)) or {}
    checkpoint = (
        conn.scalar(select(shards.c.checkpoint_json).where(shards.c.task_id == task_id)) or {}
    )
    handler = checkpoint.get("handler_state", {})
    return {
        "discovery": {
            "target": request.get("candidate_target") if request.get("mode") == "keyword" else None,
            "incomplete": bool(handler.get("discovery_incomplete")),
            "search_exhausted": bool(handler.get("discovery_exhausted")),
        },
        "planned": len(planned),
        "completed": sum(r["status"] == "completed" for r in planned),
        "attempted": sum(bool(r["coverage_json"]) or bool(r["stop_reason"]) for r in planned),
        "discovered": len(rows),
        "excluded": len(rows) - len(planned),
        "unstarted": sum(not r["coverage_json"] and not r["stop_reason"] for r in planned),
        "verified_zero": sum(
            bool(r["coverage_json"].get("accessible_exhausted"))
            and r["coverage_json"].get("root_count") == 0
            and r["coverage_json"].get("reply_count") == 0
            for r in planned
        ),
        "with_samples": sum(
            bool(r["coverage_json"].get("root_count") or r["coverage_json"].get("reply_count"))
            for r in planned
        ),
        "root_count": sum(r["coverage_json"].get("root_count", 0) for r in planned),
        "reply_count": sum(r["coverage_json"].get("reply_count", 0) for r in planned),
        "targets": rows,
    }


def completion_status(conn, task, shard):
    value = summary(conn, task["id"])
    state = shard["checkpoint_json"].get("handler_state", {})
    if (
        value["planned"]
        and value["completed"] == value["planned"]
        and not state.get("discovery_incomplete")
    ):
        return "completed"
    return "partial_completed"


def stop_target(conn, shard_id, agent_id, token, note_id, reason):
    task, shard = lock_shard(conn, shard_id)
    fence(conn, task, shard, agent_id, token)
    if task["task_type"] != "collect_note_comments" or shard["status"] != "running":
        raise CoreError("TASK_NOT_WRITABLE")
    result = conn.execute(
        update(targets)
        .where(
            targets.c.task_id == task["id"],
            targets.c.note_id == note_id,
            targets.c.status != "excluded",
        )
        .values(stop_reason=reason)
    )
    if result.rowcount != 1:
        raise CoreError("COMMENT_TARGET_NOT_IN_PLAN", "validation")
    row = (
        conn.execute(
            select(targets).where(targets.c.task_id == task["id"], targets.c.note_id == note_id)
        )
        .mappings()
        .one()
    )
    if row["status"] != "completed":
        conn.execute(
            update(targets)
            .where(targets.c.task_id == task["id"], targets.c.note_id == note_id)
            .values(status="partial" if row["coverage_json"] else "failed")
        )
    return {"recorded": True}


def candidates(conn, task_id):
    from xhs_platform.db.catalog_schema import collection_observations

    task = conn.execute(select(tasks).where(tasks.c.id == task_id)).mappings().first()
    if (
        not task
        or task["task_type"] != "collect_note_comments"
        or task["request_json"]["mode"] != "keyword"
    ):
        raise CoreError("COMMENT_SCOPE_INVALID", "validation")
    payload = task["request_json"]
    source_id = UUID(payload["source_task_id"]) if payload.get("source_task_id") else task_id
    source = conn.execute(select(tasks).where(tasks.c.id == source_id)).mappings().first()
    if not source or source["task_type"] not in ("collect_notes", "collect_note_comments"):
        raise CoreError("COMMENT_PLAN_SOURCE_MISSING", "validation")
    source_shards = list(
        conn.execute(
            select(shards).where(
                shards.c.task_id == source_id,
                shards.c.payload_json["keyword_id"].as_integer() == payload["keyword_id"],
            )
        ).mappings()
    )
    if not source_shards:
        raise CoreError("COMMENT_PLAN_SOURCE_MISSING", "validation")
    allowed = set(
        conn.scalars(
            select(source_hits.c.entity_platform_id).where(
                source_hits.c.task_id == source_id,
                source_hits.c.entity_type == "note",
                source_hits.c.keyword_id == payload["keyword_id"],
            )
        )
    )
    rows = {}
    observations = conn.execute(
        select(collection_observations)
        .where(
            collection_observations.c.task_id == source_id,
            collection_observations.c.entity_type == "note",
            collection_observations.c.entity_platform_id.in_(allowed),
            or_(
                collection_observations.c.shard_id.in_([s["id"] for s in source_shards]),
                collection_observations.c.shard_id.is_(None),
            ),
        )
        .order_by(collection_observations.c.observed_at, collection_observations.c.observation_key)
    ).mappings()
    for obs in observations:
        fields = {
            k: v
            for k, v in obs["fields_json"].items()
            if k not in ("note_comment_page", "note_detail") and v is not None
        }
        if not fields:
            continue
        value = rows.setdefault(
            obs["entity_platform_id"],
            {"note_id": obs["entity_platform_id"], "fields": {}, "precision": {}, "raw_text": {}},
        )
        value["fields"].update(fields)
        value["precision"].update(obs["precision_json"])
        value["raw_text"].update(obs["raw_text_json"])
    handler = source_shards[0]["checkpoint_json"] or {}
    state = handler.get("handler_state", {})
    return {
        "items": list(rows.values()),
        "source_task_id": str(source_id),
        "source_status": source["status"],
        "search_exhausted": state.get("stop_reason") == "no_new_note_pages"
        or state.get("discovery_exhausted", False),
    }
