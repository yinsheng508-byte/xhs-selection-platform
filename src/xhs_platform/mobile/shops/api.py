from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field, model_serializer

from xhs_platform.catalog.api import freeze_detail_policy
from xhs_platform.catalog.goods_dedup import freeze_policy
from xhs_platform.contracts.core import Contract, CoreError, Identity
from xhs_platform.mobile.shops import query
from xhs_platform.mobile.shops.resolver import resolve
from xhs_platform.tasks.api import connection
from xhs_platform.tasks.service import create_task, task_info

router = APIRouter(prefix="/api/v1", tags=["shop-collection"])


@router.get("/shops/{seller_id}/collection-goods")
def collection_goods(
    seller_id: str,
    after: str = "",
    limit: int = Query(50, ge=1, le=100),
    conn=Depends(connection, scope="function"),
):
    return query.collection_goods(conn, seller_id, after, limit)


@router.get("/shops/{seller_id}/sources")
def shop_sources(
    seller_id: str,
    after: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    conn=Depends(connection, scope="function"),
):
    return query.sources(conn, "shop", seller_id, after, limit)


@router.get("/goods/{goods_id}/sources")
def goods_sources(
    goods_id: str,
    after: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    conn=Depends(connection, scope="function"),
):
    return query.sources(conn, "goods", goods_id, after, limit)


class ResolveInput(Contract):
    seller_id: Identity | None = None
    goods_id: Identity | None = None
    link: Identity | None = None


class ShopRequest(Contract):
    idempotency_key: Identity
    entries: list[ResolveInput] = Field(min_length=1, max_length=100)
    detail_policy: Literal["identity_only", "list_only", "legacy_inline"] | None = None
    target: int = Field(default=100, ge=1, le=10000, strict=True)
    max_runtime_seconds: int = Field(default=3600, ge=1, le=3600, strict=True)
    max_operations: int = Field(default=2000, ge=1, le=100000, strict=True)
    max_swipes: int = Field(default=1000, ge=1, le=100000, strict=True)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if self.detail_policy is None:
            value.pop("detail_policy", None)
        return value


@router.post("/shops:resolve")
def resolve_shop(body: ResolveInput, conn=Depends(connection, scope="function")):
    return resolve(conn, **body.model_dump())


@router.post("/collection/shops:enqueue")
def enqueue(body: ShopRequest, conn=Depends(connection, scope="function")):
    if body.max_swipes > body.max_operations:
        raise CoreError("INVALID_PAYLOAD", "validation")
    items = {}
    for entry in body.entries:
        identity = resolve(conn, **entry.model_dump())
        seller = identity["seller_id"]
        payload = items.setdefault(
            seller,
            {
                "seller_id": seller,
                "target": body.target,
                "source_goods_ids": [],
                "qualification_rule": "sales-min-10-v1",
                "max_runtime_seconds": body.max_runtime_seconds,
                "max_operations": body.max_operations,
                "max_swipes": body.max_swipes,
            },
        )
        if (
            identity["source_goods_id"]
            and identity["source_goods_id"] not in payload["source_goods_ids"]
        ):
            payload["source_goods_ids"].append(identity["source_goods_id"])
    request = body.model_dump(mode="json")
    freeze_detail_policy(
        conn, "collect_shop_goods", body.idempotency_key, request, items, body.detail_policy
    )
    freeze_policy(conn, "collect_shop_goods", body.idempotency_key, request, items)
    tid = create_task(conn, "collect_shop_goods", request, body.idempotency_key, items)
    info = task_info(conn, tid)
    return {
        "task_id": str(tid),
        "status": info["status"],
        "total_shards": len(items),
        "mapping": [
            {"seller_id": r["payload_json"]["seller_id"], "shard_id": str(r["id"])}
            for r in info["shards"]
        ],
    }
