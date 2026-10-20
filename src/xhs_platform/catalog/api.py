import base64
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import Field, model_serializer, model_validator
from sqlalchemy import select

from xhs_platform.catalog.goods_dedup import freeze_policy
from xhs_platform.catalog.store import audit, keyword
from xhs_platform.contracts.core import (
    Contract,
    CoreError,
    Identity,
    normalize_keyword,
)
from xhs_platform.contracts.tasks import CampaignTarget
from xhs_platform.db.catalog_schema import goods, shops
from xhs_platform.db.task_schema import tasks
from xhs_platform.tasks.api import connection
from xhs_platform.tasks.service import create_task
from xhs_platform.tasks.service import row as task_row
from xhs_platform.web_query.catalog import CatalogQuery
from xhs_platform.web_query.connection import read_connection
from xhs_platform.web_query.models import CatalogPage

router = APIRouter(prefix="/api/v1", tags=["catalog-cli"])


class CollectionTask(Contract):
    task_type: Literal["collect_goods", "collect_notes", "collect_shop_goods"] = "collect_goods"
    keywords: list[Identity] = Field(default_factory=list, max_length=100)
    seller_id: Identity | None = None
    target: int | None = Field(default=None, ge=1, le=10000)
    sort_type: Literal["general", "sales", "price_asc", "price_desc"] = "general"
    detail_policy: Literal["identity_only", "list_only", "legacy_inline"] | None = None
    execution_target: CampaignTarget | None = None
    detail_top: int = Field(default=20, ge=0, le=100)
    idempotency_key: Identity
    max_runtime_seconds: int = Field(default=3600, ge=1, le=3600, strict=True)
    max_operations: int = Field(default=2000, ge=1, le=100000, strict=True)
    max_swipes: int = Field(default=1000, ge=1, le=100000, strict=True)
    focus_note_ids: list[Identity] = Field(default_factory=list, max_length=100)
    keyword_roots: list[Identity] = Field(default_factory=list, max_length=20)
    context_goods_id: Identity | None = None
    context_seller_id: Identity | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        value = handler(self)
        if self.detail_policy is None:
            value.pop("detail_policy", None)
        if self.execution_target is None:
            value.pop("execution_target", None)
        return value

    @model_validator(mode="after")
    def budget_valid(self):
        if self.execution_target is not None and self.task_type != "collect_goods":
            raise ValueError("Campaign execution target is goods-only")
        if self.task_type == "collect_notes" and self.detail_policy is not None:
            raise ValueError("Detail policy is goods/shop only")
        if self.max_swipes > self.max_operations:
            raise ValueError("Swipe budget exceeds operation budget")
        if self.task_type == "collect_notes" and self.sort_type != "general":
            raise ValueError("Notes use App general search, not product sorts")
        return self


def freeze_detail_policy(conn, task_type, key, request, items, explicit):
    old = (
        conn.execute(
            select(tasks.c.task_type, tasks.c.request_json).where(tasks.c.idempotency_key == key)
        )
        .mappings()
        .first()
    )
    # Replay the old digest exactly; all other inputs still pass create_task's digest check.
    if (
        explicit is None
        and old
        and old["task_type"] == task_type
        and "detail_policy" not in old["request_json"]
    ):
        request.pop("detail_policy", None)
        return
    policy = explicit or "identity_only"
    request["detail_policy"] = policy
    for item in items.values():
        item["detail_policy"] = policy


@router.post("/collection/tasks")
def collection_task(body: CollectionTask, conn=Depends(connection, scope="function")):
    target = body.target or (200 if body.task_type == "collect_goods" else 100)
    request = body.model_dump(mode="json", exclude={"idempotency_key"})
    note_parameters = ("focus_note_ids", "keyword_roots", "context_goods_id", "context_seller_id")
    for name in note_parameters:
        if not request.get(name):
            request.pop(name, None)
    if body.task_type == "collect_notes":
        for value, table, key in (
            (body.context_goods_id, goods, goods.c.goods_id),
            (body.context_seller_id, shops, shops.c.seller_id),
        ):
            if value is not None and conn.scalar(select(table.c.id).where(key == value)) is None:
                raise CoreError("NOTE_CONTEXT_UNKNOWN", "validation")
    items = {}
    if body.task_type == "collect_shop_goods":
        if not body.seller_id or body.keywords:
            raise CoreError("INVALID_PAYLOAD", "validation")
        items[body.seller_id] = {"seller_id": body.seller_id, "target": target}
    else:
        if not body.keywords or body.seller_id:
            raise CoreError("INVALID_PAYLOAD", "validation")
        for text in body.keywords:
            id = keyword(conn, text)
            items[normalize_keyword(text)] = {
                "keyword_id": id,
                "keyword": text,
                "target": target,
                "sort_type": body.sort_type,
                "detail_top": body.detail_top,
            }
            if body.task_type == "collect_notes":
                items[normalize_keyword(text)].update(
                    {name: request[name] for name in note_parameters if name in request}
                )
    if body.task_type in ("collect_goods", "collect_notes", "collect_shop_goods"):
        for item in items.values():
            if body.execution_target is not None:
                item["execution_target"] = body.execution_target.model_dump(mode="json")
            item.update(
                max_runtime_seconds=body.max_runtime_seconds,
                max_operations=body.max_operations,
                max_swipes=body.max_swipes,
            )
            if body.task_type == "collect_goods":
                item["qualification_rule"] = "sales-min-10-v1"
    if body.task_type != "collect_notes":
        freeze_detail_policy(
            conn, body.task_type, body.idempotency_key, request, items, body.detail_policy
        )
    freeze_policy(conn, body.task_type, body.idempotency_key, request, items)
    task_id = create_task(conn, body.task_type, request, body.idempotency_key, items)
    return {
        "task_id": task_id,
        "status": task_row(conn, tasks, task_id)["status"],
        "total_shards": len(items),
    }


def encode_cursor(at, id):
    return base64.urlsafe_b64encode(json.dumps({"at": at.isoformat(), "id": id}).encode()).decode()


def query_catalog(
    conn,
    kind,
    limit=50,
    cursor=None,
    include_pending=False,
    include_deleted=False,
    text=None,
    **filters,
):
    from xhs_platform.web_query.catalog import CatalogQuery
    from xhs_platform.web_query.catalog import query_catalog as read_catalog

    return read_catalog(
        conn,
        kind,
        CatalogQuery(
            limit=limit,
            cursor=cursor,
            include_pending=include_pending,
            include_deleted=include_deleted,
            text=text,
            **filters,
        ),
    )


READ_CONNECTION = Depends(read_connection)


@router.get("/catalog/{kind}", response_model=CatalogPage, response_model_exclude_unset=True)
def query(
    kind: Literal["goods", "shops", "notes"],
    params: Annotated[CatalogQuery, Query()],
    conn=READ_CONNECTION,
):
    from xhs_platform.web_query.catalog import query_catalog as read_catalog

    return read_catalog(conn, {"goods": "goods", "shops": "shop", "notes": "note"}[kind], params)


class SQLAudit(Contract):
    summary: Identity = Field(max_length=1000)
    sql_digest: Identity = Field(pattern=r"^[a-f0-9]{64}$")
    affected_rows: int = Field(ge=0)
    result: Literal["success", "failed"]
    actor_id: Identity | None = None


@router.post("/operations/sql-audits")
def sql_audit(body: SQLAudit, conn=Depends(connection, scope="function")):
    # SQL text/parameters are deliberately not accepted; this is explicit result registration.
    id = audit(
        conn,
        "sql",
        body.summary,
        body.affected_rows,
        result=body.result,
        sql_digest=body.sql_digest,
        actor_id=body.actor_id,
    )
    return {"audit_id": id, "status": "registered", "coverage": "explicit_registration_only"}


class IdentityRead(Contract):
    agent_id: UUID
    lease_token: Identity


@router.post("/shards/{shard_id}/goods-identities:read")
def shard_goods_identities(
    shard_id: UUID, body: IdentityRead, conn=Depends(connection, scope="function")
):
    from xhs_platform.db.catalog_schema import collection_observations as obs
    from xhs_platform.tasks.service import fence, lock_shard

    task, shard = lock_shard(conn, shard_id)
    fence(conn, task, shard, body.agent_id, body.lease_token)
    if task["task_type"] not in ("collect_goods", "collect_shop_goods"):
        raise CoreError("INVALID_PAYLOAD", "validation")
    confirmed = set(shard["checkpoint_json"].get("confirmed_ids", []))
    facts = {gid: {"seller_ids": [], "observation_key": None} for gid in confirmed}
    for index, row in enumerate(
        conn.execute(
            select(obs.c.entity_platform_id, obs.c.fields_json, obs.c.observation_key)
            .where(obs.c.shard_id == shard_id, obs.c.entity_type == "goods")
            .order_by(obs.c.observed_at, obs.c.id)
            .limit(100001)
        ).mappings()
    ):
        if index >= 100000:
            raise CoreError("IDENTITY_FACT_BUDGET", "business")
        if row["entity_platform_id"] not in facts:
            continue
        value = facts[row["entity_platform_id"]]
        value["observation_key"] = row["observation_key"]
        seller = row["fields_json"].get("seller_id")
        if seller and seller not in value["seller_ids"]:
            value["seller_ids"].append(seller)
    return {"facts": facts, "value_scope": "shard_observations_only"}
