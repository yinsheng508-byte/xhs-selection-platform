"""Persist one fenced, attributable monitoring result per task target."""

import hashlib
import os
from datetime import datetime, time, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.catalog.store import entity, project
from xhs_platform.contracts.core import CoreError, Observation, digest
from xhs_platform.db.catalog_schema import evidence_files, shops
from xhs_platform.db.task_schema import shards
from xhs_platform.monitoring.models import MonitorResult
from xhs_platform.monitoring.schema import (
    goods_monitor_observations,
    goods_monitor_targets,
    shop_monitor_observations,
    shop_monitor_targets,
)
from xhs_platform.monitoring.targets import SHANGHAI, _source, add_target
from xhs_platform.tasks.service import fence, lock_shard

TABLES = {"goods": goods_monitor_observations, "shop": shop_monitor_observations}
KEYS = {"goods": "goods_id", "shop": "seller_id"}


def _evidence(conn, *, body: bytes, kind: str, target_id: str, task_id, root: Path, at, status):
    if not body:
        return None
    sha = hashlib.sha256(body).hexdigest()
    evidence_id = uuid4()
    day = at.astimezone(SHANGHAI).date()
    # New daily bodies have their own namespace. Legacy evidence is untouched,
    # and the UUID permits bounded PK lookups during expiration without a new index.
    relative = Path("evidence/monitoring-risk" if status=="risk" else "evidence/monitoring-daily") / day.isoformat() / f"{evidence_id}.body"
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
        try:
            temporary.write_bytes(body)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    conn.execute(
        insert(evidence_files).values(
            id=evidence_id,
            kind="monitor_http_risk" if status=="risk" else "monitor_http_daily",
            relative_path=str(relative),
            sha256=sha,
            size_bytes=len(body),
            task_id=task_id,
            target_type=kind,
            target_platform_id=target_id,
            captured_at=at,
            delete_after=datetime.combine(day + timedelta(days=3650 if status=="risk" else 1), time.min, SHANGHAI),
        )
    )
    return evidence_id


def record_result(
    conn,
    result: MonitorResult,
    *,
    shard_id,
    agent_id,
    token,
    attempt_id,
    body: bytes = b"",
    evidence_root: Path | None = None,
):
    task, shard = lock_shard(conn, shard_id, monitor_control=True)
    fence(conn, task, shard, agent_id, token, attempt_id)
    kind = result.target_type
    target_id = result.target_id
    if (
        target_id is None
        or target_id not in shard["payload_json"].get("target_ids", [])
        or task["task_type"] != ("monitor_goods_run" if kind == "goods" else "monitor_shops_run")
    ):
        raise CoreError("ATTRIBUTION_MISMATCH")
    at = conn.scalar(select(func.clock_timestamp()))
    producer_at = result.fetch_metadata.finished_at
    if producer_at is None or abs((at - producer_at).total_seconds()) > 600:
        raise CoreError("MONITOR_CLOCK_INVALID", "validation")
    full = result.model_dump(mode="json")
    key = digest(
        [
            str(task["id"]),
            kind,
            target_id,
            "result" if result.status in ("success", "partial_success") else str(attempt_id),
        ]
    )
    content_digest = digest(full)
    existing = (
        conn.execute(select(TABLES[kind]).where(TABLES[kind].c.observation_key == key))
        .mappings()
        .first()
    )
    if existing is not None:
        if existing["payload_digest"] != content_digest:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        if existing['fetch_status'] in ('success','partial_success') and existing['sales_value'] is not None:
            from xhs_platform.monitoring.growth_jobs import register
            register(conn,kind,target_id,existing['id'],root=evidence_root)
        return existing["id"]
    evidence_id = _evidence(
        conn,
        body=body,
        kind=kind,
        target_id=target_id,
        task_id=task["id"],
        root=evidence_root or Path("data"),
        at=at,
        status=result.status,
    )
    metric = result.payload.sales if result.payload else None
    payload = {
        "observation_key": key,
        "payload_digest": content_digest,
        'source_context':{'identity_conflict':any(issue.code=='SELLER_IDENTITY_CONFLICT' for issue in result.issues)},
        KEYS[kind]: target_id,
        "observed_at": at,
        "producer_observed_at": producer_at,
        "sales_value": metric.value if metric else None,
        "sales_text": metric.raw_text if metric else None,
        "sales_precision": metric.precision if metric else "missing",
        "parser_version": result.parser_version,
        "normalization_version": result.normalization_version,
        "extract_source": result.extract_source,
        "fetch_status": result.status,
        "http_status": result.fetch_metadata.http_status,
        "request_url": result.fetch_metadata.request_url,
        "response_sha256": result.fetch_metadata.response_sha256,
        "content_type": result.fetch_metadata.content_type,
        "elapsed_ms": result.fetch_metadata.elapsed_ms,
        "error_code": result.error.code if result.error else None,
        "error_message": result.error.message if result.error else None,
        "task_id": task["id"],
        "shard_id": shard_id,
        "attempt_id": attempt_id,
        "evidence_ref": evidence_id,
    }
    if kind == "goods":
        payload.update(
            price_value=result.payload.price.value
            if result.payload and result.payload.price
            else None,
            price_text=result.payload.price.raw_text
            if result.payload and result.payload.price
            else None,
            seller_id=result.payload.seller_id if result.payload else None,
        )
    else:
        payload["fans_value"] = result.payload.fans.value if result.payload else None
    observation_id = conn.scalar(
        insert(TABLES[kind]).values(**payload).returning(TABLES[kind].c.id)
    )
    issues={issue.code for issue in result.issues}
    error_code=result.error.code if result.error else ''
    if error_code.startswith(('MONITOR_PARSE','MONITOR_IDENTITY','MONITOR_COMPONENT','MONITOR_SSR')) or 'SELLER_IDENTITY_CONFLICT' in issues:
        from .anomalies import protect_inputs
        from .policy_v3 import input_summary
        before=conn.execute(select(TABLES[kind]).where(TABLES[kind].c[KEYS[kind]]==target_id,
            TABLES[kind].c.id!=observation_id,TABLES[kind].c.sales_value.is_not(None),
            TABLES[kind].c.fetch_status.in_(('success','partial_success'))).order_by(TABLES[kind].c.producer_observed_at.desc()).limit(1)).mappings().first()
        summaries=[input_summary(kind,dict(payload,id=observation_id))]
        if before:summaries.insert(0,input_summary(kind,before))
        protect_inputs(conn,kind,target_id,'observation-'+str(observation_id),result.parser_version,
            error_code or 'SELLER_IDENTITY_CONFLICT',summaries)
    if result.status in ("success", "partial_success"):
        confirmed = list(shard["checkpoint_json"].get("confirmed_ids", []))
        newly_confirmed = target_id not in confirmed
        if newly_confirmed:
            confirmed.append(target_id)
        conn.execute(
            update(shards)
            .where(shards.c.id == shard_id)
            .values(
                checkpoint_json={**shard["checkpoint_json"], "confirmed_ids": confirmed},
                checkpoint_revision=shard["checkpoint_revision"] + 1,
                # confirmed_ids also contains skipped/unavailable targets.
                success_count=shard["success_count"] + int(newly_confirmed),
            )
        )
        target_table = goods_monitor_targets if kind == "goods" else shop_monitor_targets
        conn.execute(
            update(target_table)
            .where(target_table.c[KEYS[kind]] == target_id)
            .values(
                last_success_at=at,
                last_failure_code=None,
                last_failure_message=None,
                next_retry_at=None,
                baseline_ready=metric is not None and metric.value is not None,
            )
        )
        _project(conn, kind, target_id, result, producer_at, key)
        if metric is not None and metric.value is not None:
            from xhs_platform.monitoring.growth_jobs import register
            register(conn,kind,target_id,observation_id,root=evidence_root)
    else:
        target_table = goods_monitor_targets if kind == "goods" else shop_monitor_targets
        next_retry = None
        if result.status == "risk":
            next_retry = at + timedelta(seconds=(result.fetch_metadata.retry_after_seconds if result.error.code == "RATE_LIMITED" and result.fetch_metadata.retry_after_seconds is not None else 1800))
        elif result.error.retryable:
            next_retry = at + timedelta(seconds=max(
                min(60, 2 ** shard["retry_count"]),
                min(86400, result.error.retry_after_seconds or 0),
            ))
        conn.execute(
            update(target_table)
            .where(target_table.c[KEYS[kind]] == target_id)
            .values(
                last_failure_code=result.error.code,
                last_failure_message=result.error.message,
                next_retry_at=next_retry,
                **({
                    "status": "unavailable",
                    "unavailable_at": at,
                    "next_scheduled_slot": None,
                } if result.status == "unavailable" else {}),
            )
        )
    return observation_id


def _project(conn, kind, target_id, result, at, observation_key):
    payload = result.payload
    fields = {"sales": str(payload.sales.value) if payload.sales.value is not None else None}
    precision = {"sales": payload.sales.precision}
    raw = {"sales": payload.sales.raw_text} if payload.sales.raw_text is not None else {}
    if kind == "goods":
        fields.update(
            title=payload.title,
            price=str(payload.price.value)
            if payload.price and payload.price.value is not None
            else None,
            seller_id=payload.seller_id,
        )
        precision["price"] = "exact" if fields["price"] is not None else "missing"
        if payload.price and payload.price.raw_text is not None:
            raw["price"] = payload.price.raw_text
        if payload.seller_id:
            entity(conn, "shop", payload.seller_id, at)
            target = (
                conn.execute(
                    select(goods_monitor_targets).where(
                        goods_monitor_targets.c.goods_id == target_id
                    )
                )
                .mappings()
                .one()
            )
            if target["include_shop"]:
                # Associate after the verified identity has reached catalog below.
                pass
            if payload.fans.precision == "exact":
                _project_fans(
                    conn, payload.seller_id, payload.fans.value, "goods_detail", at, observation_key
                )
    else:
        fields["name"] = payload.name
        if payload.fans.precision == "exact":
            source = "goods_detail" if result.extract_source == "http_structured" else "shop_ssr"
            _project_fans(conn, target_id, payload.fans.value, source, at, observation_key)
    project(
        conn,
        kind,
        target_id,
        Observation(
            observation_key=observation_key,
            entity_type=kind,
            entity_platform_id=target_id,
            observed_at=at,
            collector_type=result.extract_source,
            parser_version=result.parser_version,
            normalization_version=result.normalization_version,
            fields=fields,
            raw_text=raw,
            precision=precision,
            source={"source_type": "manual_link", "source_ref": target_id},
        ),
    )
    if kind=='goods' and payload.seller_id and target['include_shop']:
        from xhs_platform.monitoring.enrollment import associate_shop
        associate_shop(conn,target_id,at=at)


def _project_fans(conn, seller_id, fans, source, at, key):
    if fans is None:
        return
    row = (
        conn.execute(select(shops).where(shops.c.seller_id == seller_id).with_for_update())
        .mappings()
        .one()
    )
    if row.get('deleted_at') is not None:return
    priority = {"shop_ssr": 3, "goods_detail": 2}.get(source, 1)
    meta = dict(row["current_fields_meta"])
    from xhs_platform.catalog.fans import fan_choice
    choice=fan_choice(old_source=row['fans_source'],old_at=row['fans_observed_at'],old_value=row['current_fans'],
        new_source=source,new_at=at,new_value=fans,conflict=bool(meta.get('fans_conflict')))
    if choice=='keep':return
    if choice=='conflict':
        meta['fans_conflict']={'at':at.isoformat(),'keys':[row['fans_observation_key'],key]}
        fans=None
    else:meta.pop('fans_conflict',None)
    meta["fans"] = {
        "key": key,
        "at": at.isoformat(),
        "source": "http_structured" if source == "goods_detail" else source,
        "precision": "exact",
        "priority": priority,
    }
    conn.execute(
        update(shops)
        .where(shops.c.seller_id == seller_id)
        .values(
            current_fans=fans,
            fans_source=source,
            fans_observed_at=at,
            fans_observation_key=key,
            current_fields_meta=meta,
        )
    )


def history(conn, kind, platform_id, *, limit=50, before_id=None):
    if kind not in TABLES or not 1 <= limit <= 100:
        raise CoreError("INVALID_PAYLOAD", "validation")
    table = TABLES[kind]
    query = select(table).where(table.c[KEYS[kind]] == platform_id)
    if before_id is not None:
        cursor = conn.execute(
            select(table.c.id, table.c.observed_at).where(
                table.c.id == before_id, table.c[KEYS[kind]] == platform_id
            )
        ).one_or_none()
        if cursor is None:
            raise CoreError("INVALID_CURSOR", "validation")
        query = query.where(
            or_(
                table.c.observed_at < cursor.observed_at,
                and_(table.c.observed_at == cursor.observed_at, table.c.id < cursor.id),
            )
        )
    rows = [
        dict(row)
        for row in conn.execute(
            query.order_by(table.c.observed_at.desc(), table.c.id.desc()).limit(limit + 1)
        ).mappings()
    ]
    next_id = rows[limit - 1]["id"] if len(rows) > limit else None
    return {"items": rows[:limit], "next_before_id": next_id}
