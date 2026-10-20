from typing import Literal
from uuid import UUID

from pydantic import Field

from xhs_platform.contracts.core import Contract, Error, Identity


class Registration(Contract):
    stable_instance_key: Identity
    host_id: Identity
    producer_name: Identity
    producer_version: Identity
    capabilities: list[Literal["mobile_collection", "web_monitor", "calculation"]] = Field(
        min_length=1, max_length=3
    )
    resource_slots: list[Identity] = Field(min_length=1, max_length=2)


class CampaignTarget(Contract):
    campaign_id: Identity
    device_id: Identity
    host_id: Identity


class Claim(Contract):
    agent_id: UUID
    capability: Literal["mobile_collection", "web_monitor", "calculation"]
    resource_slot: Identity
    task_id: UUID | None = None
    task_types: (
        list[
            Literal[
                "collect_goods",
                "collect_notes",
                "collect_note_comments",
                "collect_shop_goods",
                "monitor_goods_run",
                "monitor_shops_run",
                "recalculate_metrics",
            ]
        ]
        | None
    ) = Field(default=None, min_length=1, max_length=7)


class ExecutionContext(Contract):
    seller_id: Identity | None = None
    note_id: Identity | None = None
    collection_mode: Literal["shop", "comments"] | None = None
    capture_session_id: Identity | None = None
    generation: int = Field(default=0, ge=0, strict=True)
    device_id: Identity | None = None
    keyword_id: int | None = Field(default=None, ge=1, strict=True)
    sort_type: Literal["general", "sales", "price_asc", "price_desc"] | None = None
    search_id: Identity | None = None
    cursor: str | None = Field(default=None, max_length=512)


class ShardAction(Contract):
    agent_id: UUID
    lease_token: Identity
    operation_key: Identity
    expected_revision: int | None = Field(default=None, ge=0)
    handler_state: dict = Field(default_factory=dict)
    execution_context: ExecutionContext | None = None
    error: Error | None = None


class Control(Contract):
    human_cleared: bool = False


class Heartbeat(Contract):
    runtime_summary: dict = Field(default_factory=dict)
