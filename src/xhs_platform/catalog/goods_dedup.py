"""Exact ID/title admission for new mobile collection tasks; historical facts stay immutable."""

from sqlalchemy import or_, select, text

from xhs_platform.contracts.core import CoreError, digest
from xhs_platform.db.catalog_schema import collection_observations, goods
from xhs_platform.db.task_schema import tasks

POLICY = "id-and-exact-title-v1"
DUPLICATE_REASONS = {"duplicate_goods_id", "duplicate_goods_name"}


def freeze_policy(conn, task_type, key, request, items):
    if task_type not in ("collect_goods", "collect_shop_goods"):
        return
    old = (
        conn.execute(select(tasks.c.request_json).where(tasks.c.idempotency_key == key))
        .mappings()
        .first()
    )
    # Existing idempotency keys must reproduce their original task digest.
    if old and "goods_dedup_policy" not in old["request_json"]:
        return
    request["goods_dedup_policy"] = POLICY
    for item in items.values():
        item["goods_dedup_policy"] = POLICY


class GoodsAdmission:
    def __init__(self, conn, task, shard, observations):
        self.enabled = (
            task["task_type"] in ("collect_goods", "collect_shop_goods")
            and shard["payload_json"].get("goods_dedup_policy") == POLICY
        )
        self.ids, self.titles, self.owned, self.replays = set(), set(), set(), set()
        candidates = [o for o in observations if self.applies(o)]
        if not candidates:
            return
        # Serialize check + insert across mobile tasks/devices, in the same transaction.
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": int(digest(["mobile-goods", POLICY])[:15], 16)},
        )
        ids = [o.entity_platform_id for o in candidates]
        titles = [o.fields["title"] for o in candidates if self.title(o)]
        for row in conn.execute(
            select(goods.c.goods_id, goods.c.title).where(
                or_(goods.c.goods_id.in_(ids), goods.c.title.in_(titles))
            )
        ).mappings():
            self.ids.add(row["goods_id"])
            if row["title"] and row["title"].strip():
                self.titles.add(row["title"])
        self.owned = set(
            conn.scalars(
                select(collection_observations.c.entity_platform_id).where(
                    collection_observations.c.shard_id == shard["id"],
                    collection_observations.c.entity_type == "goods",
                    collection_observations.c.entity_platform_id.in_(ids),
                )
            )
        )
        self.replays = set(
            conn.scalars(
                select(collection_observations.c.observation_key).where(
                    collection_observations.c.observation_key.in_(
                        [o.observation_key for o in candidates]
                    )
                )
            )
        )

    def applies(self, obs):
        return (
            self.enabled
            and obs.entity_type == "goods"
            and obs.collector_type in ("app_capture", "app_detail")
        )

    @staticmethod
    def title(obs):
        title = obs.fields.get("title")
        return title if title and title.strip() else None

    def reason(self, obs, ledger):
        if not self.applies(obs):
            return None
        previous = ledger.get("goods-dedup:" + obs.observation_key)
        if previous:
            if previous["digest"] != digest(obs):
                raise CoreError("IDEMPOTENCY_CONFLICT")
            return previous["reason"]
        # Let the immutable observation store validate replay digests. Details for an
        # item already admitted by this shard must still be able to complete it.
        if obs.observation_key in self.replays or obs.entity_platform_id in self.owned:
            return None
        if obs.entity_platform_id in self.ids:
            return "duplicate_goods_id"
        if self.title(obs) in self.titles:
            return "duplicate_goods_name"
        return None

    def admitted(self, obs, result):
        if self.applies(obs) and not result["skipped"]:
            self.ids.add(obs.entity_platform_id)
            self.owned.add(obs.entity_platform_id)
            self.replays.add(obs.observation_key)
            if self.title(obs):
                self.titles.add(self.title(obs))
