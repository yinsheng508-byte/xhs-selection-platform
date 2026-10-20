"""Monitoring API router; integration owns registration on the root app."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field, model_validator

from xhs_platform.contracts.core import Contract
from xhs_platform.monitoring.candidates import preview
from xhs_platform.monitoring.metrics import recalculate
from xhs_platform.monitoring.observations import history
from xhs_platform.monitoring.runs import create_due, create_manual
from xhs_platform.monitoring.targets import commit_preview, control_target, list_targets
from xhs_platform.tasks.api import connection

router = APIRouter(prefix="/api/v1/monitoring", tags=["monitoring"])
CONNECTION = Depends(connection, scope="function")


class PreviewRequest(Contract):
    links: list[str] = Field(default_factory=list, max_length=500)
    task_id: UUID | None = None
    keyword_id: int | None = Field(default=None, ge=1)
    minimum_sales: int | None = Field(default=None, ge=0)
    limit: int = Field(default=500, ge=1, le=500)

    @model_validator(mode="after")
    def one_source(self):
        if bool(self.links) == bool(self.task_id or self.keyword_id):
            raise ValueError("Supply links or a collection source")
        return self


@router.post("/preview")
def preview_endpoint(body: PreviewRequest, conn=CONNECTION):
    return preview(conn, **body.model_dump())


class CommitRequest(PreviewRequest):
    preview_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    include_shops: bool = False
    add_reason: str | None = Field(default=None, max_length=1000)


@router.post("/commit")
def commit_endpoint(body: CommitRequest, conn=CONNECTION):
    return commit_preview(
        conn,
        expected_digest=body.preview_digest,
        include_shops=body.include_shops,
        add_reason=body.add_reason,
        **body.model_dump(exclude={"preview_digest", "include_shops", "add_reason"}),
    )


@router.get("/targets/{kind}")
def list_endpoint(
    kind: Literal["goods", "shop"],
    limit: int = Query(default=50, ge=1, le=100),
    after_id: int | None = Query(default=None, ge=1),
    status: Literal["active", "paused", "removed", "unavailable"] | None = None,
    conn=CONNECTION,
):
    return list_targets(conn, kind, limit, after_id, status)


@router.post("/targets/{kind}/{platform_id}:{action}")
def control_endpoint(
    kind: Literal["goods", "shop"],
    platform_id: str,
    action: Literal["pause", "resume", "remove", "skip-next"],
    conn=CONNECTION,
):
    return control_target(conn, kind, platform_id, action)


class ManualRunRequest(Contract):
    kind: Literal["goods", "shop"]
    idempotency_key: str = Field(min_length=1, max_length=200)
    target_ids: list[str] | None = Field(default=None, max_length=5000)


@router.post("/runs:create-due")
def due_endpoint(kind: Literal["goods", "shop"], conn=CONNECTION):
    return create_due(conn, kind=kind)


@router.post("/runs:create-manual")
def manual_endpoint(body: ManualRunRequest, conn=CONNECTION):
    return create_manual(conn, **body.model_dump())


@router.get("/observations/{kind}/{platform_id}")
def history_endpoint(
    kind: Literal["goods", "shop"],
    platform_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    before_id: int | None = Query(default=None, ge=1),
    conn=CONNECTION,
):
    return history(conn, kind, platform_id, limit=limit, before_id=before_id)


@router.post("/metrics/{kind}/{platform_id}:recalculate")
def recalculate_endpoint(kind: Literal["goods", "shop"], platform_id: str, conn=CONNECTION):
    return recalculate(conn, kind, platform_id)
