from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class CatalogItem(BaseModel):
    id: str
    goods_id: str | None = None
    seller_id: str | None = None
    note_id: str | None = None
    title: str | None = None
    name: str | None = None
    url_meta: dict[str, Any] | None = None
    goods_url: str | None = None
    shop_url: str | None = None
    note_url: str | None = None
    current_sales: str | None = None
    current_fans: str | None = None
    current_price: str | None = None
    price_text: str | None = None
    sales_text: str | None = None
    sales_precision: Literal["exact", "approximate", "missing"] | None = None
    qualification_status: Literal["qualified", "pending_sales"] | None = None
    status: Literal["active", "deleted"] | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    deleted_at: datetime | None = None
    current_fields_meta: dict[str, Any] = Field(default_factory=dict)
    fans_source: str | None = None
    fans_observed_at: datetime | None = None
    fans_observation_key: str | None = None
    author_id: str | None = None
    author_name: str | None = None
    published_at: datetime | None = None
    likes_count: str | None = None
    collects_count: str | None = None
    comments_count: str | None = None
    detail_level: Literal["list", "detail"] | None = None


class CatalogPage(BaseModel):
    items: list[CatalogItem]
    next_cursor: str | None
    prev_cursor: str | None
    total_count: str
    range_start: str
    range_end: str
    limit: int
    sort: str
    queried_at: datetime
