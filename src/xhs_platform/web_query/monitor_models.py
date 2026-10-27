"""Business read models; values retain decimal text across JSON."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from xhs_platform.contracts.core import utc_time


class EditionMeta(BaseModel):
    quality: dict | None = None
    partial: bool = False
    calculation_version: str | None = None
    dataset_id: str | None = None
    data_cutoff: datetime | None = None
    published_at: datetime | None = None
    reference_day: date | None = None
    stage: str | None = None
    state_as_of: datetime | None = None
    scope_changed: bool = False
    coverage: dict | None = None


class MonitorQuery(BaseModel):
    dataset_id: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=2048)
    page: int | None = Field(default=None, ge=1, le=1000000)
    view: Literal["all", "mine", "growth", "low-fan", "sales-7d", "favorites"] = "all"
    activity_scope: Literal['recent','historical'] = 'recent'

    @field_validator("view", mode="before")
    @classmethod
    def legacy_view(cls, value):
        return "favorites" if value == "failed" else value

    category: str | None = Field(default=None, max_length=36)
    text: str | None = Field(default=None, max_length=256)
    name_text: str | None = Field(default=None, max_length=256)
    shop_text: str | None = Field(default=None, max_length=256)
    price_min: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    price_max: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    sales_min: int | None = Field(default=None, ge=0, le=9223372036854775807)
    sales_max: int | None = Field(default=None, ge=0, le=9223372036854775807)
    fans_min: int | None = Field(default=None, ge=0, le=9223372036854775807)
    fans_max: int | None = Field(default=None, ge=0, le=9223372036854775807)
    shop_sales_min: int | None = Field(default=None, ge=0, le=9223372036854775807)
    shop_sales_max: int | None = Field(default=None, ge=0, le=9223372036854775807)
    shop_growth_min: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    shop_growth_max: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    ratio_min: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    ratio_max: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    growth_max: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    monitor_status: Literal["active", "paused", "removed", "unavailable", "collected"] | None = None
    success_from: datetime | None = None
    success_to: datetime | None = None
    growth_min: Decimal | None = Field(default=None, ge=0, le=Decimal("1e20"))
    sales_precision: Literal["exact", "approximate", "missing"] | None = None
    sort_by: (
        Literal[
            "name",
            "category_name",
            "shop_name",
            "shop_sales",
            "shop_growth",
            "monitor_status",
            "created_at",
            "last_success_at",
            "current_sales",
            "current_price",
            "current_fans",
            "sales_fans_ratio",
            "estimated_24h_growth",
            "estimated_daily_revenue",
            "seven_day_sales",
        ]
        | None
    ) = None
    sort_direction: Literal["asc", "desc"] = "desc"

    @model_validator(mode="after")
    def times(self):
        if self.page is not None and self.cursor:
            raise ValueError("Page and cursor cannot be combined")
        if self.category and self.category != "none":
            self.category = str(UUID(self.category))
        for field in ("success_from", "success_to"):
            if getattr(self, field) is not None:
                setattr(self, field, utc_time(getattr(self, field)))
        if self.success_from and self.success_to and self.success_from > self.success_to:
            raise ValueError("Inverted time range")
        for prefix in ("price", "sales", "fans", "growth", "shop_sales", "shop_growth", "ratio"):
            low, high = getattr(self, f"{prefix}_min"), getattr(self, f"{prefix}_max")
            if low is not None and high is not None and low > high:
                raise ValueError("Inverted numeric range")
        return self


class MonitorItem(BaseModel):
    is_mine: bool = False
    is_favorite: bool = False
    id: str
    platform_id: str
    name: str | None = None
    category_id: str | None = None
    category_name: str | None = None
    url: str | None = None
    seller_id: str | None = None
    shop_name: str | None = None
    shop_url: str | None = None
    url_meta: dict | None = None
    current_price: str | None = None
    price_observed_at: datetime | None = None
    metric_context: dict = Field(default_factory=dict)
    current_fans: str | None = None
    sales_fans_ratio: str | None = None
    sales_fans_ratio_precision: str | None = None
    shop_sales: str | None = None
    shop_sales_precision: str | None = None
    shop_growth: str | None = None
    shop_growth_precision: str | None = None
    shop_observed_at: datetime | None = None
    fans_source: str | None = None
    fans_observed_at: datetime | None = None
    monitor_status: Literal["active", "paused", "removed", "unavailable", "collected"]
    add_source: str
    add_reason: str | None = None
    created_at: datetime
    baseline_ready: bool
    last_success_at: datetime | None = None
    next_scheduled_slot: datetime | None = None
    next_retry_at: datetime | None = None
    last_failure_code: str | None = None
    last_failure_message: str | None = None
    current_observation_id: str | None = None
    current_observed_at: datetime | None = None
    latest_observed_at: datetime | None = None
    latest_fetch_status: str | None = None
    current_sales: str | None = None
    sales_text: str | None = None
    sales_precision: str
    previous_observation_id: str | None = None
    previous_observed_at: datetime | None = None
    previous_value: str | None = None
    delta_value: str | None = None
    interval_hours: str | None = None
    seven_day_sales: str | None = None
    seven_day_precision: str | None = None
    seven_day_start: date | None = None
    seven_day_end: date | None = None
    seven_day_start_sales: str | None = None
    seven_day_end_sales: str | None = None
    estimated_24h_growth: str | None = None
    growth_observed_at: datetime | None = None
    growth_is_fallback: bool = False
    input_precision: str | None = None
    calculation_version: str | None = None
    ineligible_reason: str | None = None
    cover_url: str | None = None
    image_status: str | None = None
    source_goods_id: str | None = None
    source_keyword_id: str | None = None
    source_task_id: str | None = None


class PageMeta(EditionMeta):
    next_cursor: str | None
    prev_cursor: str | None
    total_count: str
    range_start: str
    range_end: str
    limit: int
    sort: str
    queried_at: datetime


class MonitorPage(PageMeta):
    items: list[MonitorItem]


class TargetStats(BaseModel):
    total: str
    active: str
    paused: str
    unavailable: str
    failed: str
    last_success_at: datetime | None = None


class MonitorRun(BaseModel):
    task_id: str
    status: str
    scheduled_slot: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    success_count: str
    failure_count: str
    total_shards: int
    completed_shards: int
    failed_shards: int
    missed: bool | None = None
    catch_up: bool | None = None
    error_message: str | None = None


class MonitorOverview(EditionMeta):
    goods: TargetStats
    shops: TargetStats
    successful_observations_24h: str
    completed_tasks_today: str
    failed_tasks_today: str
    partial_tasks_today: str
    goods_growth_max: str | None
    shop_growth_max: str | None
    rankings: dict[str, list[MonitorItem]]
    latest_runs: dict[str, MonitorRun | None]
    queried_at: datetime


class TrendPoint(BaseModel):
    metric_context: dict | None = None
    stored_observed_at: datetime | None = None
    received_at: datetime | None = None
    origin: str = "native_monitor"
    id: str
    observed_at: datetime
    sales_value: str | None
    sales_text: str | None
    sales_precision: str
    fetch_status: str
    parser_version: str
    normalization_version: str
    extract_source: str
    error_code: str | None = None
    error_message: str | None = None
    previous_observation_id: str | None = None
    previous_observed_at: datetime | None = None
    previous_value: str | None = None
    delta_value: str | None = None
    interval_hours: str | None = None
    estimated_24h_growth: str | None = None
    input_precision: str | None = None
    calculation_version: str | None = None
    ineligible_reason: str | None = None


class TrendPage(EditionMeta):
    calculation_version: str | None = None
    granularity: Literal["raw", "day"] = "raw"
    platform_id: str
    range: Literal["24h", "7d", "30d"]
    window_start: datetime
    window_end: datetime
    points: list[TrendPoint]
    next_cursor: str | None
    complete: bool


class DetailQuery(BaseModel):
    limit: int = Field(default=50, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=2048)


class RelatedGoodsQuery(DetailQuery):
    sort_by: Literal["last_seen_at", "estimated_24h_growth", "estimated_daily_revenue"] = "last_seen_at"
    sort_direction: Literal["asc", "desc"] = "desc"


class MonitorDetail(EditionMeta):
    item: MonitorItem
    linked_shop_monitored: bool | None = None
    queried_at: datetime


class ObservationPage(PageMeta):
    items: list[TrendPoint]


class SourceItem(BaseModel):
    id: str
    source_type: str
    source_ref: str
    keyword_id: str | None = None
    keyword: str | None = None
    task_id: str | None = None
    sort_type: str | None = None
    hit_at: datetime


class SourcePage(PageMeta):
    source_access: str | None = None
    items: list[SourceItem]


class RelatedGoodsItem(BaseModel):
    id: str
    goods_id: str
    title: str | None = None
    goods_url: str | None = None
    shop_url: str | None = None
    url_meta: dict | None = None
    current_price: str | None = None
    current_sales: str | None = None
    sales_precision: str | None = None
    estimated_24h_growth: str | None = None
    growth_observed_at: datetime | None = None
    growth_is_fallback: bool = False
    input_precision: str | None = None
    last_seen_at: datetime
    monitor_status: str | None = None


class RelatedGoodsPage(PageMeta):
    items: list[RelatedGoodsItem]
