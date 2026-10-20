from datetime import datetime
from typing import Annotated
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator
from xhs_platform.contracts.core import normalize_keyword
from xhs_platform.web_query.monitor_models import DetailQuery, PageMeta


class CategoryName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def clean(cls, value):
        value = normalize_keyword(value)
        if not value or len(value) > 64:
            raise ValueError("Category name is empty or too long")
        return value


class CategoryItem(BaseModel):
    id: str
    name: str
    goods_count: str
    created_at: datetime


class CategoryList(BaseModel):
    items: list[CategoryItem]


class CategoryGoodsQuery(DetailQuery):
    text: str | None = Field(default=None, max_length=256)
    category: str | None = Field(default=None, max_length=36)

    @field_validator("category")
    @classmethod
    def valid_category(cls, value):
        return category_filter(value)


def category_filter(value):
    if value is None or value == "none":
        return value
    return str(UUID(value))


class CategoryGoods(BaseModel):
    id: str
    goods_id: str
    title: str | None
    current_sales: str | None
    current_price: str | None
    sales_precision: str | None
    category_id: str | None
    category_name: str | None
    monitor_status: str | None
    last_seen_at: datetime


class CategoryGoodsPage(PageMeta):
    items: list[CategoryGoods]


class AssignGoods(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category_id: UUID | None = None
    goods_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        min_length=1, max_length=100
    )


class CategoryMonitorPreview(BaseModel):
    category_id: str
    category_name: str
    total_count: str
    goods_added: str
    already_present: str
    removed_count: str
    members_digest: str


class CategoryMonitorCommit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    members_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class CategoryMonitorResult(CategoryMonitorPreview):
    status: str = "committed"


class CategoryChangeResult(BaseModel):
    status: str
    affected_count: str = "0"
