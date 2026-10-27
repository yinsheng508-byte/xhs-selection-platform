"""C1 revision 0001 definitions. Keep historical definitions stable."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    MetaData,
    Numeric,
    Table,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    metadata = MetaData()


metadata = Base.metadata


def c(name, type_=Text, **kwargs):
    return Column(name, type_, **kwargs)


def identity():
    return c("id", BigInteger, primary_key=True, autoincrement=True)


def j(name):
    return c(name, JSONB, nullable=False, server_default="{}")


def dt(name, default=False, **kwargs):
    return c(
        name, DateTime(timezone=True), server_default=func.now() if default else None, **kwargs
    )


def lifecycle():
    return [
        c("status", nullable=False, server_default="active"),
        dt("deleted_at"),
        CheckConstraint(
            "status IN ('active','deleted') AND ((status='deleted') = (deleted_at IS NOT NULL))"
        ),
    ]


def facts():
    return [
        dt("first_seen_at", True, nullable=False),
        dt("last_seen_at", True, nullable=False),
        j("current_fields_meta"),
    ]


shops = Table(
    "shops",
    metadata,
    identity(),
    c("seller_id", nullable=False, unique=True),
    c("name"),
    c("shop_url"),
    c("current_sales", BigInteger),
    c("sales_text"),
    c("sales_precision"),
    c("current_fans", BigInteger),
    c("fans_source"),
    dt("fans_observed_at"),
    c("fans_observation_key"),
    *facts(),
    *lifecycle(),
    CheckConstraint("current_sales IS NULL OR current_sales >= 0"),
    CheckConstraint("current_fans IS NULL OR current_fans >= 0"),
)
goods = Table(
    "goods",
    metadata,
    identity(),
    c("goods_id", nullable=False, unique=True),
    c("title"),
    c("goods_url"),
    Column("seller_id", Text, ForeignKey("shops.seller_id", ondelete="RESTRICT")),
    c("current_price", Numeric(20, 4)),
    c("price_text"),
    c("current_sales", BigInteger),
    c("sales_text"),
    c("sales_precision"),
    c("qualification_status", nullable=False, server_default="pending_sales"),
    *facts(),
    *lifecycle(),
    CheckConstraint("qualification_status IN ('pending_sales','qualified')"),
    CheckConstraint("current_price IS NULL OR current_price >= 0"),
    CheckConstraint("current_sales IS NULL OR current_sales >= 0"),
    Index("ix_goods_seller", "seller_id", "id"),
    Index("ix_goods_seen", "last_seen_at", "id"),
)
notes = Table(
    "notes",
    metadata,
    identity(),
    c("note_id", nullable=False, unique=True),
    c("title"),
    c("note_url"),
    c("author_id"),
    c("author_name"),
    dt("published_at"),
    c("likes_count", BigInteger),
    c("collects_count", BigInteger),
    c("comments_count", BigInteger),
    c("detail_level", server_default="list", nullable=False),
    *facts(),
    CheckConstraint("detail_level IN ('list','detail')"),
    CheckConstraint(
        "(likes_count IS NULL OR likes_count>=0) AND (collects_count IS NULL OR collects_count>=0) AND (comments_count IS NULL OR comments_count>=0)"
    ),
)
keywords = Table(
    "keywords",
    metadata,
    identity(),
    c("text", nullable=False),
    c("normalized_text", nullable=False, unique=True),
    c("normalization_version", nullable=False, server_default="keyword-norm-v1"),
    c("source_type", nullable=False),
    c("source_ref"),
    c("status", nullable=False, server_default="active"),
    dt("last_collected_at"),
    dt("created_at", True, nullable=False),
    CheckConstraint("status IN ('active','disabled')"),
)
source_hits = Table(
    "source_hits",
    metadata,
    identity(),
    c("hit_key", nullable=False, unique=True),
    c("entity_type", nullable=False),
    c("entity_platform_id", nullable=False),
    c("source_type", nullable=False),
    c("source_ref", nullable=False),
    Column("keyword_id", BigInteger, ForeignKey("keywords.id", ondelete="RESTRICT")),
    c("task_id", UUID),
    c("sort_type"),
    dt("hit_at", True, nullable=False),
    j("metadata_json"),
    Index("ix_source_entity", "entity_type", "entity_platform_id", "hit_at"),
    Index("ix_source_keyword", "keyword_id", "hit_at", "id"),
)
evidence_files = Table(
    "evidence_files",
    metadata,
    c("id", UUID, primary_key=True),
    c("kind", nullable=False),
    c("relative_path", nullable=False),
    c("sha256", nullable=False),
    c("size_bytes", BigInteger, nullable=False),
    c("task_id", UUID),
    c("target_type"),
    c("target_platform_id"),
    dt("captured_at", True, nullable=False),
    dt("delete_after", nullable=False),
    CheckConstraint("relative_path NOT LIKE '/%' AND relative_path NOT LIKE '%..%'"),
    CheckConstraint("size_bytes >= 0"),
)
collection_observations = Table(
    "collection_observations",
    metadata,
    identity(),
    c("observation_key", nullable=False, unique=True),
    c("payload_digest", nullable=False),
    c("entity_type", nullable=False),
    c("entity_platform_id", nullable=False),
    dt("observed_at", nullable=False),
    dt("producer_observed_at", nullable=False),
    dt("received_at", True, nullable=False),
    j("fields_json"),
    j("raw_text_json"),
    j("precision_json"),
    j("field_status_json"),
    c("collector_type", nullable=False),
    c("parser_version", nullable=False),
    c("normalization_version", nullable=False),
    c("producer_name", nullable=False),
    c("producer_version", nullable=False),
    c("task_id", UUID),
    c("shard_id", UUID),
    c("attempt_id", UUID),
    c("agent_id", UUID),
    c("device_id"),
    j("capture_context"),
    Column("evidence_ref", UUID, ForeignKey("evidence_files.id", ondelete="RESTRICT")),
    c("qualified", Boolean, nullable=False, server_default="false"),
    Index("ix_observation_entity", "entity_type", "entity_platform_id", "observed_at", "id"),
)
operation_audits = Table(
    "operation_audits",
    metadata,
    identity(),
    c("operation_type", nullable=False),
    c("actor_type", nullable=False),
    c("actor_id"),
    c("target_type"),
    c("target_ref"),
    c("summary", nullable=False),
    c("sql_digest"),
    c("affected_rows", BigInteger, nullable=False),
    c("result", nullable=False),
    dt("created_at", True, nullable=False),
    CheckConstraint("result IN ('success','failed')"),
    Index("ix_audit_time", "created_at"),
)
# Durable per-object request reservations must be indexed at collection speed.
Index('ix_audit_operation_target_time',operation_audits.c.operation_type,
      operation_audits.c.target_ref,operation_audits.c.created_at)
Index('ix_goods_deleted_id',goods.c.goods_id,postgresql_where=goods.c.deleted_at.is_not(None))
Index('ix_shops_deleted_id',shops.c.seller_id,postgresql_where=shops.c.deleted_at.is_not(None))
CATALOG_TABLES = [
    shops,
    goods,
    notes,
    keywords,
    source_hits,
    evidence_files,
    collection_observations,
    operation_audits,
]
