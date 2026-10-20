from uuid import UUID, uuid5, NAMESPACE_URL
from pathlib import PurePosixPath

from pydantic import Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import Contract, Identity, Timestamp
from xhs_platform.db.catalog_schema import evidence_files
from xhs_platform.tasks.service import lock_shard, fence

from fastapi import APIRouter, Depends

from xhs_platform.collection import authorize_recovery, ingest_batch
from xhs_platform.contracts.batch import Batch
from xhs_platform.contracts.core import CoreError
from xhs_platform.tasks.api import connection

router = APIRouter(prefix="/api/v1", tags=["ingest"])


@router.post("/shards/{shard_id}/observations:batch")
def upload(shard_id: UUID, body: Batch, conn=Depends(connection, scope="function")):
    if shard_id != body.shard_id:
        raise CoreError("ATTRIBUTION_MISMATCH")
    return ingest_batch(conn, body)


@router.post("/shards/{shard_id}/recover-upload")
def recover(shard_id: UUID, body: Batch, conn=Depends(connection, scope="function")):
    if shard_id != body.shard_id:
        raise CoreError("ATTRIBUTION_MISMATCH")
    return authorize_recovery(conn, body)


class EvidenceRegistration(Contract):
    agent_id: UUID
    attempt_id: UUID
    lease_token: Identity
    kind: Identity
    relative_path: Identity
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=0, le=20 * 1024 * 1024, strict=True)
    captured_at: Timestamp
    delete_after: Timestamp
    target_type: str | None = None
    target_platform_id: Identity | None = None

    @model_validator(mode="after")
    def safe(self):
        p = PurePosixPath(self.relative_path)
        if (
            p.is_absolute()
            or ".." in self.relative_path
            or "\\" in self.relative_path
            or self.delete_after <= self.captured_at
        ):
            raise ValueError("Invalid evidence metadata")
        return self


@router.post("/shards/{shard_id}/evidence")
def register_evidence(shard_id: UUID, body: EvidenceRegistration, conn=Depends(connection, scope="function")):
    task, shard = lock_shard(conn, shard_id)
    fence(conn, task, shard, body.agent_id, body.lease_token, body.attempt_id)
    identity = uuid5(NAMESPACE_URL, str(task["id"]) + ":" + body.relative_path)
    value = body.model_dump(exclude={"agent_id", "attempt_id", "lease_token"})
    value.update(id=identity, task_id=task["id"])
    old = (
        conn.execute(select(evidence_files).where(evidence_files.c.id == identity))
        .mappings()
        .first()
    )
    if old and any(old[k] != v for k, v in value.items()):
        raise CoreError("IDEMPOTENCY_CONFLICT")
    if not old:
        conn.execute(insert(evidence_files).values(**value))
    return {"evidence_ref": str(identity), "status": "registered"}
