"""Thin C3 response adapter. Monitoring owns selection/calculation; Integration installs it."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, model_validator

from xhs_platform.web_query.connection import read_connection

RankingName = Literal["goods-growth", "shop-growth", "low-fan-high-sales"]


class RankingItem(BaseModel):
    metric_id: str
    platform_id: str
    previous_observation_id: str
    current_observation_id: str
    previous_value: str
    current_value: str
    delta_value: str
    interval_hours: str
    estimated_24h_growth: str
    input_precision: Literal["exact", "approximate"]
    calculated_at: datetime
    current_observed_at: datetime
    previous_observed_at: datetime
    current_sales_text: str | None = None
    previous_sales_text: str | None = None
    monitor_status: Literal["active", "paused", "removed", "unavailable"]
    name: str | None = None
    url: str | None = None
    price: str | None = None
    seller_id: str | None = None
    fans: str | None = None
    fans_source: str | None = None
    fans_observed_at: datetime | None = None
    calculation_version: str

    @model_validator(mode="before")
    @classmethod
    def decimal_text(cls, row):
        row = dict(row)
        integers = {
            "metric_id",
            "previous_observation_id",
            "current_observation_id",
            "previous_value",
            "current_value",
            "delta_value",
            "fans",
        }
        for key in integers | {"interval_hours", "estimated_24h_growth", "price"}:
            value = row.get(key)
            if value is None:
                continue
            if type(value) is int or isinstance(value, Decimal):
                value = str(value)
            # No conversion from JSON floats: precision may already be lost.
            if (
                not isinstance(value, str)
                or not value
                or (key in integers and not value.isdecimal())
            ):
                raise ValueError("C3 numeric fields must retain decimal precision")
            number = Decimal(value)
            if not number.is_finite() or number < 0:
                raise ValueError("Invalid C3 numeric field")
            row[key] = value
        return row


class RankingPage(BaseModel):
    ranking: RankingName
    items: list[RankingItem]
    next_cursor: str | None


def ranking_router(service, *, calculation_version: str):
    """Mount instead of the raw M05 ranking router; never duplicate its SQL."""
    router = APIRouter(prefix="/api/v1/rankings", tags=["web-rankings-read"])
    read = Depends(read_connection)

    @router.get("/{name}", response_model=RankingPage)
    def ranking(
        name: RankingName,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        after: Annotated[str | None, Query(max_length=2048)] = None,
        conn=read,
    ):
        result = service(conn, name, limit=limit, after=after)
        result = {
            **result,
            "items": [
                {"calculation_version": calculation_version() if callable(calculation_version) else calculation_version, **row} for row in result["items"]
            ],
        }
        return RankingPage.model_validate(result)

    return router
