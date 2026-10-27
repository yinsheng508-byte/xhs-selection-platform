"""Monitoring tables on the existing Core metadata; migration owned by integration."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Table,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from xhs_platform.db.catalog_schema import c, dt, identity, metadata


def target_columns(platform_column, platform_table):
    return [
        Column(
            platform_column,
            ForeignKey(f"{platform_table}.{platform_column}", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        c("status", nullable=False, server_default="active"),
        c("add_source", nullable=False),
        c("add_reason"),
        Column("source_keyword_id", BigInteger, ForeignKey("keywords.id", ondelete="RESTRICT")),
        Column("source_task_id", UUID, ForeignKey("tasks.id", ondelete="RESTRICT")),
        c("source_goods_id"),
        c("include_shop", Boolean, nullable=False, server_default="false"),
        c("baseline_ready", Boolean, nullable=False, server_default="false"),
        dt("last_scheduled_slot"),
        dt("next_scheduled_slot"),
        dt("next_retry_at"),
        dt("last_success_at"),
        c("last_failure_code"),
        c("last_failure_message"),
        dt("unavailable_at"),
        dt("created_at", True, nullable=False),
        dt("updated_at", True, nullable=False),
        CheckConstraint("status IN ('active','paused','removed','unavailable')"),
    ]


goods_monitor_targets = Table(
    "goods_monitor_targets",
    metadata,
    identity(),
    *target_columns("goods_id", "goods"),
    Index("ix_goods_monitor_due", "status", "next_scheduled_slot", "id"),
)
shop_monitor_targets = Table(
    "shop_monitor_targets",
    metadata,
    identity(),
    *target_columns("seller_id", "shops"),
    Index("ix_shop_monitor_due", "status", "next_scheduled_slot", "id"),
)

goods_images = Table(
    "goods_images",
    metadata,
    identity(),
    Column("goods_id", ForeignKey("goods.goods_id", ondelete="RESTRICT"), nullable=False),
    c("image_kind", nullable=False, server_default="monitor_cover"),
    c("source_url"),
    c("local_path"),
    c("sha256"),
    c("width", BigInteger),
    c("height", BigInteger),
    c("download_status", nullable=False, server_default="pending"),
    c("error_code"),
    dt("created_at", True, nullable=False),
    dt("delete_after"),
    CheckConstraint("image_kind = 'monitor_cover'"),
    CheckConstraint("download_status IN ('pending','saved','failed','missing_url')"),
    Index("uq_goods_monitor_cover", "goods_id", "image_kind", unique=True),
)

monitor_access_budget = Table(
    "monitor_access_budget",
    metadata,
    identity(),
    dt("window_start", nullable=False, unique=True),
    c("requests_used", BigInteger, nullable=False, server_default="0"),
    CheckConstraint("requests_used >= 0"),
)


def observation_columns(platform_column, platform_table):
    return [
        c("origin", nullable=False, server_default="native_monitor"),
        c("source_context", JSONB, nullable=False, server_default="{}"),
        c("observation_key", nullable=False, unique=True),
        c("payload_digest", nullable=False),
        Column(platform_column, ForeignKey(f"{platform_table}.{platform_column}"), nullable=False),
        dt("observed_at", nullable=False),
        dt("producer_observed_at", nullable=False),
        dt("received_at", True, nullable=False),
        c("sales_value", BigInteger),
        c("sales_text"),
        c("sales_precision", nullable=False),
        c("parser_version", nullable=False),
        c("normalization_version", nullable=False),
        c("extract_source", nullable=False),
        c("fetch_status", nullable=False),
        c("http_status", Integer),
        c("request_url"),
        c("response_sha256"),
        c("content_type"),
        c("elapsed_ms", BigInteger),
        c("error_code"),
        c("error_message"),
        Column("task_id", UUID, ForeignKey("tasks.id", ondelete="RESTRICT")),
        Column("shard_id", UUID, ForeignKey("task_shards.id", ondelete="RESTRICT")),
        Column("attempt_id", UUID, ForeignKey("task_attempts.id", ondelete="RESTRICT")),
        Column("evidence_ref", UUID, ForeignKey("evidence_files.id", ondelete="RESTRICT")),
        CheckConstraint("sales_value IS NULL OR sales_value >= 0"),
        CheckConstraint("sales_precision IN ('exact','approximate','missing')"),
        CheckConstraint("(sales_value IS NULL) = (sales_precision = 'missing')"),
        CheckConstraint(
            "fetch_status IN ('success','partial_success','failed','risk','unavailable')"
        ),
    ]


goods_monitor_observations = Table(
    "goods_monitor_observations",
    metadata,
    identity(),
    *observation_columns("goods_id", "goods"),
    c("price_value", Numeric(20, 4)),
    c("price_text"),
    c("seller_id"),
    Index("ix_goods_monitor_history", "goods_id", "observed_at", "id"),
    Index("ix_goods_monitor_observations_sampling", "goods_id", "producer_observed_at", "id"),
)
shop_monitor_observations = Table(
    "shop_monitor_observations",
    metadata,
    identity(),
    *observation_columns("seller_id", "shops"),
    c("fans_value", BigInteger),
    Index("ix_shop_monitor_history", "seller_id", "observed_at", "id"),
    Index("ix_shop_monitor_observations_sampling", "seller_id", "producer_observed_at", "id"),
)

growth_metrics = Table(
    "growth_metrics",
    metadata,
    identity(),
    c("target_type", nullable=False),
    c("target_platform_id", nullable=False),
    c("previous_observation_id", BigInteger),
    c("current_observation_id", BigInteger, nullable=False),
    c("previous_value", BigInteger),
    c("current_value", BigInteger, nullable=False),
    c("delta_value", BigInteger),
    c("interval_hours", Numeric(20, 8)),
    c("estimated_24h_growth", Numeric(20, 4)),
    c("input_precision", nullable=False),
    c("calculation_version", nullable=False),
    c("input_digest"),
    c("policy_context", JSONB, nullable=False, server_default="{}"),
    c("rank_eligible", Boolean, nullable=False),
    c("ineligible_reason"),
    dt("calculated_at", True, nullable=False),
    CheckConstraint("target_type IN ('goods','shop')"),
    Index(
        "uq_growth_input",
        "target_type",
        "target_platform_id",
        "current_observation_id",
        "calculation_version",
        unique=True,
    ),
    Index("ix_growth_rank", "target_type", "rank_eligible", "estimated_24h_growth", "id"),
)

MONITOR_TABLES = [
    goods_monitor_targets,
    shop_monitor_targets,
    goods_images,
    monitor_access_budget,
    goods_monitor_observations,
    shop_monitor_observations,
    growth_metrics,
]
