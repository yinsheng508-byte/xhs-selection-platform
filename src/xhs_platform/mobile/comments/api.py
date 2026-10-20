from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from xhs_platform.contracts.core import Contract, Identity
from xhs_platform.tasks.api import connection

from . import service
from .query import read_comments

router = APIRouter(prefix="/api/v1", tags=["note-comments"])


class Creation(Contract):
    request: service.CommentRequest
    idempotency_key: Identity


class Plan(Contract):
    agent_id: UUID
    lease_token: Identity
    expected_revision: int = Field(ge=0)
    choices: list[service.Selection] = Field(min_length=1, max_length=1000)


@router.post("/comment-collections")
def create(body: Creation, conn=Depends(connection)):
    return {"task_id": service.create(conn, body.request, body.idempotency_key)}


@router.post("/shards/{shard_id}/comment-plan")
def freeze(shard_id: UUID, body: Plan, conn=Depends(connection)):
    return service.freeze_plan(
        conn, shard_id, body.agent_id, body.lease_token, body.expected_revision, body.choices
    )


@router.get("/catalog/notes/{note_id}/comments")
def comments(
    note_id: str,
    task_id: UUID | None = None,
    after: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    conn=Depends(connection),
):
    return read_comments(conn, note_id, task_id=task_id, after=after, limit=limit)


class TargetStop(Contract):
    agent_id: UUID
    lease_token: str
    note_id: str
    reason: str = Field(min_length=1, max_length=256)


@router.post("/shards/{shard_id}/comment-target-stop")
def stop(shard_id: UUID, body: TargetStop, conn=Depends(connection)):
    return service.stop_target(
        conn, shard_id, body.agent_id, body.lease_token, body.note_id, body.reason
    )


@router.get("/comment-collections/{task_id}/candidates")
def candidates(task_id: UUID, conn=Depends(connection)):
    return service.candidates(conn, task_id)
