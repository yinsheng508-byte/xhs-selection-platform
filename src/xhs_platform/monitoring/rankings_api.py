"""C3 ranking router; root registration belongs to integration."""

from typing import Literal

from fastapi import APIRouter, Depends, Query

from xhs_platform.monitoring.rankings import ranking
from xhs_platform.tasks.api import connection

router = APIRouter(prefix="/api/v1/rankings", tags=["rankings"])
CONNECTION = Depends(connection)


@router.get("/{name}")
def get_ranking(
    name: Literal["goods-growth", "shop-growth", "low-fan-high-sales"],
    limit: int = Query(default=50, ge=1, le=100),
    after: str | None = None,
    conn=CONNECTION,
):
    return ranking(conn, name, limit=limit, after=after)
