"""Additive schema proposal; Integration owns the Alembic revision sequence."""

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, Table, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from xhs_platform.db.catalog_schema import metadata

keyword_roots = Table(
    "keyword_roots",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("root_text", Text, nullable=False),
    Column("normalized_root", Text, nullable=False, unique=True),
    Column("normalization_version", Text, nullable=False, server_default="keyword-norm-v1"),
    Column("source_type", Text, nullable=False),
    Column("source_ref", Text, nullable=False),
    Column("sources_json", JSONB, nullable=False, server_default="[]"),
    Column("suggested_combinations", JSONB, nullable=False, server_default="[]"),
    Column("status", Text, nullable=False, server_default="active"),
    Column("last_used_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('active','disabled')"),
)
