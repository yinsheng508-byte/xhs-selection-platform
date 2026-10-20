"""Revision 0003 persistent ingest receipts."""

from sqlalchemy import Column, ForeignKey, Table
from sqlalchemy.dialects.postgresql import UUID

from xhs_platform.db.catalog_schema import c, dt, j, metadata

receipts = Table(
    "ingest_receipts",
    metadata,
    c("receipt_id", UUID, primary_key=True),
    c("batch_key", nullable=False, unique=True),
    Column("task_id", UUID, ForeignKey("tasks.id", ondelete="RESTRICT"), nullable=False),
    Column("shard_id", UUID, ForeignKey("task_shards.id", ondelete="RESTRICT"), nullable=False),
    c("payload_digest", nullable=False),
    c("contract_version", nullable=False),
    j("response_json"),
    dt("committed_at", True, nullable=False),
)
