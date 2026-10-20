"""Three-page read router; Integration mounts install(app) on the root API."""

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from xhs_platform.categories.api import router as category_router
from xhs_platform.web_query.connection import read_connection
from xhs_platform.web_query.cover_read import cover_response
from xhs_platform.web_query.detail import detail, observations, related_goods, sources
from xhs_platform.web_query.monitor_list import monitor_list
from xhs_platform.web_query.monitor_models import (
    DetailQuery,
    MonitorDetail,
    MonitorOverview,
    MonitorPage,
    MonitorQuery,
    ObservationPage,
    RelatedGoodsPage,
    RelatedGoodsQuery,
    SourcePage,
    TrendPage,
)
from xhs_platform.web_query.overview import overview
from xhs_platform.web_query.trend import trend

router = APIRouter(prefix="/api/v1", tags=["monitor-web-read"])
READ = Depends(read_connection)


@router.get("/dashboard/overview", response_model=MonitorOverview)
def overview_endpoint(conn=READ):
    return overview(conn)


@router.get("/monitoring/goods", response_model=MonitorPage)
def goods_list(query: Annotated[MonitorQuery, Query()], conn=READ):
    return monitor_list(conn, "goods", query)


@router.get("/monitoring/shops", response_model=MonitorPage)
def shop_list(query: Annotated[MonitorQuery, Query()], conn=READ):
    return monitor_list(conn, "shop", query)


@router.get("/monitoring/goods/{goods_id}/cover")
def cover(goods_id: str, request: Request):
    # A page loads many covers at once. Acquire/use/release in the same thread
    # so waiting dependency checkouts cannot starve the endpoint that frees them.
    with contextmanager(read_connection)(request) as conn:
        return cover_response(conn, goods_id, request.app.state.monitor_data_root)


@router.get("/monitoring/goods/{platform_id}/trend", response_model=TrendPage)
def goods_trend(
    platform_id: str,
    range: Literal["24h", "7d", "30d"] = "7d",
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
    granularity: Literal["raw", "day"] = "raw",
    conn=READ,
):
    return trend(conn, "goods", platform_id, range, cursor=cursor, limit=limit, granularity=granularity)


@router.get("/monitoring/shops/{platform_id}/trend", response_model=TrendPage)
def shop_trend(
    platform_id: str,
    range: Literal["24h", "7d", "30d"] = "7d",
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
    granularity: Literal["raw", "day"] = "raw",
    conn=READ,
):
    return trend(conn, "shop", platform_id, range, cursor=cursor, limit=limit, granularity=granularity)


@router.get("/monitoring/goods/{platform_id}", response_model=MonitorDetail)
def goods_detail(platform_id: str, conn=READ):
    return detail(conn, "goods", platform_id)


@router.get("/monitoring/goods/{platform_id}/observations", response_model=ObservationPage)
def goods_observations(platform_id: str, query: Annotated[DetailQuery, Query()], conn=READ):
    return observations(conn, "goods", platform_id, query)


@router.get("/monitoring/goods/{platform_id}/sources", response_model=SourcePage)
def goods_sources(platform_id: str, query: Annotated[DetailQuery, Query()], conn=READ):
    return sources(conn, "goods", platform_id, query)


@router.get("/monitoring/shops/{platform_id}", response_model=MonitorDetail)
def shop_detail(platform_id: str, conn=READ):
    return detail(conn, "shop", platform_id)


@router.get("/monitoring/shops/{platform_id}/observations", response_model=ObservationPage)
def shop_observations(platform_id: str, query: Annotated[DetailQuery, Query()], conn=READ):
    return observations(conn, "shop", platform_id, query)


@router.get("/monitoring/shops/{platform_id}/sources", response_model=SourcePage)
def shop_sources(platform_id: str, query: Annotated[DetailQuery, Query()], conn=READ):
    return sources(conn, "shop", platform_id, query)


@router.get("/monitoring/shops/{platform_id}/goods", response_model=RelatedGoodsPage)
def shop_goods(platform_id: str, query: Annotated[RelatedGoodsQuery, Query()], conn=READ):
    return related_goods(conn, platform_id, query)


def install(app):
    app.state.monitor_data_root = Path(os.environ.get("XHS_MONITOR_DATA_ROOT", "data")).resolve()
    if not getattr(app.state, "monitor_web_installed", False):
        app.include_router(router)
        app.include_router(category_router)
        app.state.monitor_web_installed = True
    return app


def create_app():
    """Same Core factory for isolated candidate browser verification."""
    from xhs_platform.core.api import create_app as core_app

    return install(core_app())
