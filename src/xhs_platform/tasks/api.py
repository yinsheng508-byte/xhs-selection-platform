from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from xhs_platform.contracts.core import CoreError, canonical
from xhs_platform.contracts.tasks import Claim, Control, Heartbeat, Registration, ShardAction
from xhs_platform.tasks import service

router = APIRouter(prefix="/api/v1", tags=["core"])


def connection(request: Request):
    with request.app.state.engine.begin() as conn:
        yield conn


@router.post("/agents/register")
def register(body: Registration, conn=Depends(connection, scope="function")):
    id = service.register(
        conn,
        body.stable_instance_key,
        body.host_id,
        body.producer_name,
        body.producer_version,
        body.capabilities,
        body.resource_slots,
    )
    return {"agent_id": id}


@router.post("/agents/{agent_id}/heartbeat")
def heartbeat(agent_id: UUID, body: Heartbeat, conn=Depends(connection, scope="function")):
    return service.heartbeat(conn, agent_id, body.runtime_summary)


@router.post("/shards/claim")
def claim(body: Claim, conn=Depends(connection, scope="function")):
    return {
        "shard": service.claim(
            conn, body.agent_id, body.capability, body.resource_slot, task_types=body.task_types,
            task_id=body.task_id,
        )
    }


@router.post("/shards/{shard_id}/{action}")
def action(
    shard_id: UUID,
    action: Literal["start", "renew", "checkpoint", "complete", "fail"],
    body: ShardAction,
    conn=Depends(connection, scope="function"),
):
    payload = body.model_dump(
        mode="json", exclude={"agent_id", "lease_token", "operation_key"}, exclude_none=True
    )
    if len(canonical(payload).encode()) > 1024 * 1024:
        raise CoreError("INVALID_PAYLOAD", "validation")
    return service.shard_action(
        conn, shard_id, body.agent_id, body.lease_token, action, body.operation_key, payload
    )


@router.get("/tasks/{task_id}")
def get(task_id: UUID, conn=Depends(connection, scope="function")):
    return service.task_info(conn, task_id)


@router.post("/tasks/{task_id}:{action}")
def control(
    task_id: UUID,
    action: Literal["pause", "resume", "cancel", "retry-failed"],
    body: Control,
    conn=Depends(connection, scope="function"),
):
    return service.control(conn, task_id, action, body.human_cleared)
