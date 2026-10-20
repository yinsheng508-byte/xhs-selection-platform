"""Read-only registered-Agent summaries. Never construct the writable Outbox."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select

from xhs_platform.contracts.core import digest
from xhs_platform.db.task_schema import agents, shards


class RuntimeBinding(BaseModel):
    agent_id: UUID
    stable_instance_key: str
    host_id: str
    path: Path


class CheckpointSummary(BaseModel):
    task_id: str
    shard_id: str
    device_id: str
    local_revision: int
    center_confirmed_revision: int
    updated_at: datetime
    current: bool


class RuntimeSummary(BaseModel):
    status: Literal[
        "ok",
        "missing",
        "unbound",
        "identity_mismatch",
        "busy",
        "unreadable",
        "schema_unsupported",
        "corrupt",
    ]
    source: Literal["sqlite", "heartbeat"]
    sampled_at: datetime | None = None
    pending_count: str | None = None
    sending_count: str | None = None
    blocked_count: str | None = None
    pending_bytes: str | None = None
    last_confirmed_at: datetime | None = None
    checkpoints: list[CheckpointSummary] = Field(default_factory=list)


class AgentRuntime(BaseModel):
    agent_id: str
    stable_instance_key: str
    host_id: str
    status: str
    heartbeat_at: datetime
    local_status: RuntimeSummary | None = None
    reported_status: RuntimeSummary | None = None


class RuntimePage(BaseModel):
    items: list[AgentRuntime]
    queried_at: datetime
    truncated: bool = False


def epoch(value):
    return datetime.fromtimestamp(value, UTC) if value is not None else None


def local_summary(binding, active_shards):
    empty = {"source": "sqlite", "sampled_at": datetime.now(UTC)}
    path = binding.path
    if not path.is_absolute():
        return RuntimeSummary(status="identity_mismatch", **empty)
    if not path.is_file():
        return RuntimeSummary(status="missing", **empty)
    db = None
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            return RuntimeSummary(status="schema_unsupported", **empty)
        needed = {
            "pending_upload": {"state", "size_bytes"},
            "task_checkpoint": {
                "task_id",
                "shard_id",
                "device_id",
                "local_revision",
                "center_confirmed_revision",
                "updated_at",
            },
            "upload_receipt": {"confirmed_at"},
        }
        for table, columns in needed.items():
            names = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
            if not columns.issubset(names):
                return RuntimeSummary(status="schema_unsupported", **empty)
        counts = {
            r["state"]: r["n"]
            for r in db.execute("SELECT state,count(*) AS n FROM pending_upload GROUP BY state")
        }
        size = db.execute("SELECT coalesce(sum(size_bytes),0) FROM pending_upload").fetchone()[0]
        confirmed = db.execute("SELECT max(confirmed_at) FROM upload_receipt").fetchone()[0]
        checkpoints = [
            CheckpointSummary(
                **{
                    k: r[k]
                    for k in (
                        "task_id",
                        "shard_id",
                        "device_id",
                        "local_revision",
                        "center_confirmed_revision",
                    )
                },
                updated_at=epoch(r["updated_at"]),
                current=(r["shard_id"], r["device_id"]) in active_shards,
            )
            for r in db.execute(
                "SELECT task_id,shard_id,device_id,local_revision,center_confirmed_revision,updated_at FROM task_checkpoint ORDER BY updated_at DESC,shard_id,device_id LIMIT 4"
            )
        ]
        return RuntimeSummary(
            status="ok",
            **empty,
            pending_count=str(counts.get("pending", 0)),
            sending_count=str(counts.get("sending", 0)),
            blocked_count=str(counts.get("blocked", 0)),
            pending_bytes=str(size),
            last_confirmed_at=epoch(confirmed),
            checkpoints=checkpoints,
        )
    except sqlite3.OperationalError as exc:
        code = (
            "busy"
            if getattr(exc, "sqlite_errorcode", None)
            in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            else "unreadable"
        )
        return RuntimeSummary(status=code, **empty)
    except (sqlite3.DatabaseError, ValueError, TypeError, OverflowError, OSError):
        return RuntimeSummary(status="corrupt", **empty)
    finally:
        if db is not None:
            db.close()


def reported_summary(raw, heartbeat_at):
    # Never forward an arbitrary producer dict. Packet counts, not catalog counts.
    if not isinstance(raw, dict):
        return RuntimeSummary(status="missing", source="heartbeat")
    selected = {}
    for field in ("pending_count", "sending_count", "blocked_count", "pending_bytes"):
        value = raw.get(field)
        if (type(value) is int and value >= 0) or (
            isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 20
        ):
            selected[field] = str(value)
    return RuntimeSummary(
        status="ok" if selected else "missing",
        source="heartbeat",
        sampled_at=heartbeat_at,
        **selected,
    )


def runtime_page(conn, bindings, host_id):
    records = list(conn.execute(select(agents).order_by(agents.c.id).limit(101)).mappings())
    # One bounded join-free query; no per-agent task query.
    active = (
        list(
            conn.execute(
                select(shards.c.lease_owner, shards.c.id, shards.c.resource_key).where(
                    shards.c.status.in_(["leased", "running"]),
                    shards.c.lease_owner.in_([r["id"] for r in records[:100]]),
                )
            ).mappings()
        )
        if records
        else []
    )
    items = []
    for record in records[:100]:
        agent_id = str(record["id"])
        common = {
            "agent_id": agent_id,
            "stable_instance_key": record["stable_instance_key"],
            "host_id": record["host_id"],
            "status": record["status"],
            "heartbeat_at": record["heartbeat_at"],
        }
        if record["host_id"] != host_id:
            common["reported_status"] = reported_summary(
                record["runtime_summary_json"], record["heartbeat_at"]
            )
        else:
            binding = bindings.get(agent_id)
            if binding is None:
                common["local_status"] = RuntimeSummary(status="unbound", source="sqlite")
            elif (
                binding.host_id != host_id
                or binding.stable_instance_key != record["stable_instance_key"]
                or str(binding.agent_id) != agent_id
            ):
                common["local_status"] = RuntimeSummary(status="identity_mismatch", source="sqlite")
            else:
                own = {
                    (str(r["id"]), slot)
                    for r in active
                    if str(r["lease_owner"]) == agent_id
                    for slot in record["resource_slots_json"]
                    if r["resource_key"] == digest([record["host_id"], slot])
                }
                common["local_status"] = local_summary(binding, own)
        items.append(AgentRuntime(**common))
    return RuntimePage(items=items, queried_at=datetime.now(UTC), truncated=len(records) > 100)


def read_bindings_file(path):
    """Server-selected local config; never a client parameter."""
    if not path:
        return []
    file = Path(path)
    if file.stat().st_size > 64 * 1024:
        raise ValueError("Runtime binding configuration too large")
    data = json.loads(file.read_text())
    if not isinstance(data, list) or len(data) > 100:
        raise ValueError("Invalid runtime binding configuration")
    bindings = [RuntimeBinding.model_validate(row) for row in data]
    if len({str(b.agent_id) for b in bindings}) != len(bindings):
        raise ValueError("Duplicate runtime binding")
    return bindings
