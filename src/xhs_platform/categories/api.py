from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends, Query
from xhs_platform.tasks.api import connection
from xhs_platform.web_query.connection import read_connection
from . import service
from .models import (
    AssignGoods,
    CategoryChangeResult,
    CategoryGoodsPage,
    CategoryGoodsQuery,
    CategoryList,
    CategoryMonitorCommit,
    CategoryMonitorPreview,
    CategoryMonitorResult,
    CategoryName,
)

router = APIRouter(prefix="/api/v1/product-categories", tags=["product-categories"])
READ = Depends(read_connection)
WRITE = Depends(connection, scope="function")


@router.get("", response_model=CategoryList)
def categories(conn=READ):
    return service.list_categories(conn)


@router.get("/goods", response_model=CategoryGoodsPage)
def goods(query: Annotated[CategoryGoodsQuery, Query()], conn=READ):
    return service.goods_page(conn, query)


@router.post("", response_model=CategoryChangeResult)
def create(body: CategoryName, conn=WRITE):
    return service.save_category(conn, body.name)


@router.post("/assign", response_model=CategoryChangeResult)
def assign(body: AssignGoods, conn=WRITE):
    return service.assign_goods(conn, body)


@router.patch("/{category_id}", response_model=CategoryChangeResult)
def rename(category_id: UUID, body: CategoryName, conn=WRITE):
    return service.save_category(conn, body.name, category_id)


@router.delete("/{category_id}", response_model=CategoryChangeResult)
def remove(category_id: UUID, conn=WRITE):
    return service.remove_category(conn, category_id)


@router.get("/{category_id}/monitor-preview", response_model=CategoryMonitorPreview)
def preview(category_id: UUID, conn=READ):
    return service.monitor_preview(conn, category_id)


@router.post("/{category_id}/monitor", response_model=CategoryMonitorResult)
def monitor(category_id: UUID, body: CategoryMonitorCommit, conn=WRITE):
    return service.monitor_commit(conn, category_id, body.members_digest)
