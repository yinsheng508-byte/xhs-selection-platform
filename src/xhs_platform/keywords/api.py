from typing import Literal

from xhs_platform.keywords import roots
from fastapi import APIRouter, Depends, Query

from xhs_platform.keywords import service
from xhs_platform.keywords.models import KeywordPack
from xhs_platform.tasks.api import connection

router = APIRouter(prefix="/api/v1", tags=["keywords"])


@router.post("/keywords:enqueue")
def enqueue(body: KeywordPack, conn=Depends(connection, scope="function")):
    return service.enqueue(conn, body)


@router.get("/keywords")
def keywords(
    after: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    conn=Depends(connection, scope="function"),
):
    return service.query(conn, after, limit)


@router.get("/keywords/{keyword_id}/sources")
def sources(
    keyword_id: int,
    after: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    conn=Depends(connection, scope="function"),
):
    return service.sources(conn, keyword_id, after, limit)


@router.post("/keyword-roots")
def save_root(body: roots.RootInput, conn=Depends(connection, scope="function")):
    return roots.save(conn, body)


@router.get("/keyword-roots")
def query_roots(
    after: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    conn=Depends(connection, scope="function"),
):
    return roots.query(conn, after, limit)


@router.get("/keyword-roots/{root_id}")
def get_root(root_id: int, conn=Depends(connection, scope="function")):
    return roots.get(conn, root_id)


@router.post("/keyword-roots/{root_id}:status")
def root_status(
    root_id: int, status: Literal["active", "disabled"], conn=Depends(connection, scope="function")
):
    return roots.set_status(conn, root_id, status)


@router.post("/keyword-roots/{root_id}:combine")
def combine_root(root_id: int, body: roots.Combination, conn=Depends(connection, scope="function")):
    return roots.combine(conn, root_id, body)
