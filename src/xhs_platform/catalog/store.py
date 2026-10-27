from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError, Observation, digest, normalize_keyword
from xhs_platform.db.catalog_schema import (
    collection_observations,
    goods,
    keywords,
    notes,
    operation_audits,
    shops,
    source_hits,
)

TABLES = {"goods": goods, "shop": shops, "note": notes}
KEYS = {"goods": "goods_id", "shop": "seller_id", "note": "note_id"}


def keyword(conn, text, source_type="user_input", source_ref=None):
    normalized = normalize_keyword(text)
    conn.execute(
        insert(keywords)
        .values(
            text=text, normalized_text=normalized, source_type=source_type, source_ref=source_ref
        )
        .on_conflict_do_nothing(index_elements=["normalized_text"])
    )
    return conn.scalar(select(keywords.c.id).where(keywords.c.normalized_text == normalized))


def audit(
    conn,
    operation_type,
    summary,
    affected_rows,
    actor_type="codex",
    actor_id=None,
    target_type=None,
    target_ref=None,
    result="success",
    sql_digest=None,
):
    return conn.scalar(
        insert(operation_audits)
        .values(
            operation_type=operation_type,
            summary=summary,
            affected_rows=affected_rows,
            actor_type=actor_type,
            actor_id=actor_id,
            target_type=target_type,
            target_ref=target_ref,
            result=result,
            sql_digest=sql_digest,
        )
        .returning(operation_audits.c.id)
    )


def entity(conn, kind, platform_id, at):
    table = TABLES[kind]
    key = KEYS[kind]
    new = (
        conn.scalar(
            insert(table)
            .values(**{key: platform_id, "first_seen_at": at, "last_seen_at": at})
            .on_conflict_do_nothing(index_elements=[key])
            .returning(table.c.id)
        )
        is not None
    )
    row = (
        conn.execute(select(table).where(table.c[key] == platform_id).with_for_update())
        .mappings()
        .one()
    )
    return row, new


def project(conn, kind, platform_id, observation, fans_priority=None):
    row, new = entity(conn, kind, platform_id, observation.observed_at)
    if row.get("deleted_at") is not None:
        return new
    fields = observation.fields
    meta = dict(row["current_fields_meta"])
    values = {}
    marker = (observation.observed_at.isoformat(), observation.observation_key)
    for name, value in fields.items():
        if value is None or name == "fans" and kind == "goods":
            continue
        if name == "note_comment_page":
            continue  # Independent comment projection, never a notes column or detail downgrade.
        if name == "note_detail":
            # Detail contents remain immutable facts; current_fields_meta is only a pointer.
            previous = meta.get(name, {})
            detail_marker = (datetime.fromisoformat(value['source_observed_at']).isoformat(), observation.observation_key)
            prior = conn.scalar(select(collection_observations.c.fields_json).where(
                collection_observations.c.observation_key == previous.get('key')))
            old_detail = (prior or {}).get('note_detail',{})
            downgrade = (old_detail.get('body_text') is not None and value.get('body_text') is None
                or old_detail.get('body_completeness') == 'complete' and value.get('body_completeness') != 'complete')
            if not downgrade and detail_marker >= (previous.get("at", ""), previous.get("key", "")):
                meta[name] = {"key": observation.observation_key, "at": detail_marker[0],
                              "verified_at": marker[0], "source": observation.collector_type,
                              "input_source": value['source_kind'], "precision": None}
            continue
        if kind == "note" and name == "detail_level" and row["detail_level"] == "detail" and value == "list":
            continue
        if kind == "goods" and name == "seller_id" and row["seller_id"] and value != row["seller_id"]:
            meta["seller_id_conflict"] = {"existing": row["seller_id"], "incoming": value,
                "key": observation.observation_key, "at": marker[0]}
            audit(conn, "seller_identity_conflict", "Conflicting seller fact retained; current relationship preserved",
                  1, target_type="goods", target_ref=platform_id, result="success")
            continue
        previous = meta.get(name, {})
        previous_marker = (previous.get("at", ""), previous.get("key", ""))
        if name != "fans" and marker < previous_marker:
            continue
        if name == "fans":
            if observation.precision.get('fans')!='exact' and previous.get('precision')=='exact':
                continue
            priority = {
                "shop_ssr": 3,
                "http_structured": 2,
                "browser_dom": 3,
                "app_capture": 1,
                "app_detail": 1,
            }[observation.collector_type]
            priority = fans_priority if fans_priority is not None else priority
            from xhs_platform.catalog.fans import fan_choice
            choice=fan_choice(old_source=row.get('fans_source'),old_at=row.get('fans_observed_at'),
                old_value=row.get('current_fans'),new_source=observation.collector_type,
                new_at=observation.observed_at,new_value=int(value),conflict=bool(meta.get('fans_conflict')))
            if choice=='keep':continue
            if choice=='conflict':
                meta['fans_conflict']={'at':marker[0],'keys':[previous.get('key'),observation.observation_key]}
            else:meta.pop('fans_conflict',None)
            values.update(
                current_fans=None if choice=='conflict' else int(value),
                fans_source=observation.collector_type,
                fans_observed_at=observation.observed_at,
                fans_observation_key=observation.observation_key,
            )
        elif name == "sales":
            values.update(
                current_sales=int(value),
                sales_text=observation.raw_text.get(name),
                sales_precision=observation.precision[name],
            )
        elif name == "price":
            values.update(current_price=Decimal(value), price_text=observation.raw_text.get(name))
        elif name == "published_at":
            values[name] = datetime.fromisoformat(value)
        elif name.endswith("_count"):
            values[name] = int(value)
        else:
            values[name] = value
        meta[name] = {
            "key": observation.observation_key,
            "at": marker[0],
            "source": observation.collector_type,
            "precision": observation.precision.get(name),
            "priority": priority if name == "fans" else 0,
        }
    if (
        kind == "goods"
        and observation.collector_type in ("app_capture", "app_detail")
        and fields.get("sales") is not None
        and int(fields["sales"]) >= 10
    ):
        values["qualification_status"] = "qualified"
    values["first_seen_at"] = min(row["first_seen_at"], observation.observed_at)
    values["last_seen_at"] = max(row["last_seen_at"], observation.observed_at)
    values["current_fields_meta"] = meta
    conn.execute(update(TABLES[kind]).where(TABLES[kind].c.id == row["id"]).values(**values))
    return new


def ingest(
    conn, observation, task_id=None, shard_id=None, producer_name="fixture", producer_version="1"
):
    observation = Observation.model_validate(observation)
    if observation.fields.get("note_comment_page") and task_id is None:
        raise CoreError("COMMENT_LEASE_REQUIRED", "validation")
    now = conn.scalar(select(func.clock_timestamp()))
    if observation.observed_at > now + timedelta(minutes=5):
        raise CoreError("INVALID_OBSERVATION_TIME", "validation")
    fields = observation.fields
    if (
        observation.entity_type == "goods"
        and observation.collector_type in ("app_capture", "app_detail")
        and fields.get("sales") is not None
        and int(fields["sales"]) < 10
    ):
        return {"inserted": 0, "reused": 0, "new_entities": 0, "new_hits": 0, "skipped": 1}
    payload = observation.model_dump(mode="json")
    observation_digest = digest(
        {
            "observation": payload,
            "task_id": str(task_id) if task_id else None,
            "shard_id": str(shard_id) if shard_id else None,
        }
    )
    origin = observation.origin
    values = dict(
        observation_key=observation.observation_key,
        payload_digest=observation_digest,
        entity_type=observation.entity_type,
        entity_platform_id=observation.entity_platform_id,
        observed_at=observation.observed_at,
        producer_observed_at=observation.observed_at,
        fields_json=fields,
        raw_text_json=observation.raw_text,
        precision_json=observation.precision,
        field_status_json=observation.field_status,
        collector_type=observation.collector_type,
        parser_version=observation.parser_version,
        normalization_version=observation.normalization_version,
        producer_name=producer_name,
        producer_version=producer_version,
        task_id=task_id,
        shard_id=shard_id,
        evidence_ref=observation.evidence_ref,
        qualified=observation.entity_type == "goods"
        and fields.get("sales") is not None
        and int(fields["sales"]) >= 10,
    )
    if origin:
        values.update(
            attempt_id=origin.attempt_id,
            agent_id=origin.agent_id,
            device_id=origin.device_id,
            capture_context=origin.model_dump(mode="json"),
        )
    inserted = conn.scalar(
        insert(collection_observations)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["observation_key"])
        .returning(collection_observations.c.id)
    )
    if inserted is None:
        old = (
            conn.execute(
                select(collection_observations).where(
                    collection_observations.c.observation_key == observation.observation_key
                )
            )
            .mappings()
            .one()
        )
        if old["payload_digest"] != observation_digest:
            raise CoreError("IDEMPOTENCY_CONFLICT")
        return {"inserted": 0, "reused": 1, "new_entities": 0, "new_hits": 0, "skipped": 0}
    seller = fields.get("seller_id")
    if observation.entity_type == "goods" and seller:
        entity(conn, "shop", seller, observation.observed_at)
    new = project(conn, observation.entity_type, observation.entity_platform_id, observation)
    if (
        observation.entity_type == "goods"
        and seller
        and fields.get("fans") is not None
        and observation.precision.get("fans") == "exact"
    ):
        shop_observation = observation.model_copy(
            update={
                "entity_type": "shop",
                "entity_platform_id": seller,
                "fields": {"fans": fields["fans"]},
            }
        )
        project(
            conn,
            "shop",
            seller,
            shop_observation,
            fans_priority=2
            if observation.collector_type in ("app_detail", "http_structured", "browser_dom")
            else 1,
        )
    source = observation.source
    hit = conn.scalar(
        insert(source_hits)
        .values(
            hit_key=source.key(observation.entity_type, observation.entity_platform_id, task_id),
            entity_type=observation.entity_type,
            entity_platform_id=observation.entity_platform_id,
            task_id=task_id,
            hit_at=observation.observed_at,
            **source.model_dump(),
        )
        .on_conflict_do_nothing(index_elements=["hit_key"])
        .returning(source_hits.c.id)
    )
    if observation.entity_type == "note" and fields.get("note_comment_page"):
        from xhs_platform.mobile.comments.persistence import persist as persist_comments
        persist_comments(conn, observation, task_id)
    relation_hits = 0
    if observation.entity_type == "note" and fields.get("note_detail"):
        from xhs_platform.mobile.notes.persistence import persist

        relation_hits = persist(conn, observation, task_id)
    elif observation.entity_type == "goods":
        # No change to legacy deployments before the Integration-owned notes schema is applied.
        from sqlalchemy import inspect
        if inspect(conn).has_table("note_goods_relations"):
            from xhs_platform.mobile.notes.persistence import reconcile_goods

            relation_hits = reconcile_goods(conn, observation.entity_platform_id)
    return {
        "inserted": 1,
        "reused": 0,
        "new_entities": int(new),
        "new_hits": int(hit is not None) + relation_hits,
        "skipped": 0,
    }


def soft_delete(conn, kind, platform_id, restore=False):
    if kind not in ("goods", "shop"):
        raise CoreError("INVALID_PAYLOAD", "validation")
    table = TABLES[kind]
    row = conn.execute(
        update(table)
        .where(table.c[KEYS[kind]] == platform_id)
        .values(
            status="active" if restore else "deleted",
            deleted_at=None if restore else func.clock_timestamp(),
        )
        .returning(table.c.id)
    ).first()
    audit(
        conn,
        "restore" if restore else "soft_delete",
        "Explicit entity lifecycle change",
        int(row is not None),
        target_type=kind,
        target_ref=platform_id,
    )
    return bool(row)
