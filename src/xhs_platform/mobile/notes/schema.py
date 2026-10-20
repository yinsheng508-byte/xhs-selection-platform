"""Relations metadata and a migration helper; final Alembic revision belongs to Integration."""

from sqlalchemy import Column, DateTime, ForeignKey, Index, Table, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from xhs_platform.db.catalog_schema import metadata
import xhs_platform.db.task_schema  # noqa: F401 -- register relation FK targets

note_goods_relations = Table(
    "note_goods_relations",
    metadata,
    Column("relation_key", Text, primary_key=True),
    Column("note_id", Text, ForeignKey("notes.note_id", ondelete="RESTRICT"), nullable=False),
    Column("goods_id", Text, nullable=False),
    Column("seller_id", Text),
    Column("relation_type", Text, nullable=False),
    Column("source_field", Text, nullable=False),
    Column("source_url", Text),
    Column(
        "observation_key",
        Text,
        ForeignKey("collection_observations.observation_key", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "evidence_ref", UUID(as_uuid=True), ForeignKey("evidence_files.id", ondelete="RESTRICT")
    ),
    Column("task_id", UUID(as_uuid=True), ForeignKey("tasks.id", ondelete="RESTRICT")),
    Column(
        "keyword_id",
        metadata.tables["keywords"].c.id.type,
        ForeignKey("keywords.id", ondelete="RESTRICT"),
    ),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("note_id", "goods_id", "relation_type"),
    Index("ix_note_rel_goods", "goods_id", "note_id"),
)


def upgrade(connection):
    """Call once from the Integration-owned migration, or in an isolated test schema."""
    note_goods_relations.create(connection, checkfirst=True)
