"""Only two projections; immutable page history reuses Core observations."""

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, Table, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from xhs_platform.db.catalog_schema import Base

comments = Table(
    "note_comments",
    Base.metadata,
    Column("note_id", Text, ForeignKey("notes.note_id"), primary_key=True),
    Column("comment_id", Text, primary_key=True),
    Column("root_comment_id", Text, nullable=False),
    Column("fields_json", JSONB, nullable=False),
    Column("fields_meta", JSONB, nullable=False),
    Column("first_seen_at", DateTime(timezone=True), nullable=False),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_note_comments_root", comments.c.note_id, comments.c.root_comment_id, comments.c.comment_id
)

targets = Table(
    "note_comment_targets",
    Base.metadata,
    Column("task_id", UUID(as_uuid=True), ForeignKey("tasks.id"), primary_key=True),
    Column("note_id", Text, primary_key=True),
    Column("position", Integer, nullable=False),
    Column("selection_json", JSONB, nullable=False),
    Column("coverage_json", JSONB, nullable=False, server_default="{}"),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("stop_reason", Text),
)
Index("ix_note_comment_target_order", targets.c.task_id, targets.c.position)


def upgrade(connection):
    comments.create(connection, checkfirst=True)
    targets.create(connection, checkfirst=True)
