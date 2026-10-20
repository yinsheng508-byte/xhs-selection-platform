"""Attributable capture events -> durable outbox -> center receipts."""

import hashlib
from pathlib import Path
from uuid import uuid4

from xhs_platform.catalog.goods_dedup import DUPLICATE_REASONS, POLICY
from xhs_platform.contracts.batch import Batch
from xhs_platform.contracts.core import CoreError, digest


class Publisher:
    def __init__(
        self, center, lease, box, device_id, state, evidence_root=None, evidence_prefix="goods"
    ):
        self.center, self.lease, self.box = center, lease, box
        self.device_id, self.state = device_id, state
        self.revision = lease.shard["checkpoint_revision"]
        self.evidence_root = Path(evidence_root).resolve() if evidence_root else None
        self.evidence_prefix = evidence_prefix
        self.confirmed = set(lease.shard["checkpoint_json"].get("confirmed_ids", []))

    def sync_deduplicated(self, checkpoint):
        if self.lease.shard["payload_json"].get("goods_dedup_policy") == POLICY:
            rejected = {
                v["target_id"] for v in checkpoint.get("results", {}).values()
                if v.get("reason") in DUPLICATE_REASONS
            }
            self.state["deduplicated_ids"] = sorted(rejected)
            for name in ("details", "seller_queue"):
                for gid in rejected:
                    self.state.get(name, {}).pop(gid, None)
            self.state["pending_sales_ids"] = [
                gid for gid in self.state.get("pending_sales_ids", []) if gid not in rejected
            ]

    def save(self):
        self.box.save_checkpoint(
            self.lease.shard["id"],
            self.device_id,
            self.lease.shard["task_id"],
            self.lease.shard["attempt_id"],
            {"handler_state": self.state, "device_id": self.device_id},
            self.revision,
        )

    def checkpoint(self, context=None):
        self.lease.check()
        self.save()
        payload = {"expected_revision": self.revision, "handler_state": self.state}
        if context is not None:
            payload["execution_context"] = context
        receipt = self.lease.action("checkpoint", **payload)
        self.revision = receipt["checkpoint_revision"]
        self.save()
        return receipt

    def origin(self, event):
        stamp = event["context"]
        return {
            "agent_id": self.lease.agent_id,
            "attempt_id": str(self.lease.shard["attempt_id"]),
            "device_id": self.device_id,
            "capture_session_id": stamp["capture_session_id"],
            "generation": stamp["generation"],
            "request_page_key": event["request_page_key"],
        }

    def validate_event(self, event, binding):
        stamp = event.get("context") or {}
        payload = self.lease.shard["payload_json"]
        expected = {
            "task_id": str(self.lease.shard["task_id"]),
            "shard_id": str(self.lease.shard["id"]),
            "attempt_id": str(self.lease.shard["attempt_id"]),
            "agent_id": self.lease.agent_id,
            "device_id": self.device_id,
            "keyword_id": str(payload["keyword_id"]),
            "keyword": payload["keyword"],
            "sort_type": payload.get("sort_type", "general"),
            "capture_session_id": binding["capture_session_id"],
            "generation": binding["generation"],
        }
        if event.get("attribution_status") != "current" or any(
            stamp.get(k) != v for k, v in expected.items()
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        if not event.get("request_page_key") or not stamp.get("search_id"):
            raise CoreError("ATTRIBUTION_MISMATCH")
        page = event.get("payload") or {}
        if page.get("parse_status") != "success" or not page.get("page_complete"):
            raise CoreError("CAPTURE_PAGE_INCOMPLETE", "technical")

    def evidence(self, event):
        ref = event.get("evidence_ref")
        if not ref or self.evidence_root is None:
            return None
        path = (self.evidence_root / ref["relative_path"]).resolve()
        if not path.is_relative_to(self.evidence_root) or not path.is_file():
            raise CoreError("EVIDENCE_PATH_INVALID", "validation")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != ref["sha256"] or len(data) != ref["size_bytes"]:
            raise CoreError("EVIDENCE_DIGEST_MISMATCH", "validation")
        body = self.lease.auth | {"attempt_id": str(self.lease.shard["attempt_id"])}
        body.update(
            {k: ref[k] for k in ("kind", "sha256", "size_bytes", "captured_at", "delete_after")}
        )
        body["relative_path"] = self.evidence_prefix.rstrip("/") + "/" + ref["relative_path"]
        response = self.center.request(
            "POST", "/shards/" + str(self.lease.shard["id"]) + "/evidence", body
        )
        return response["evidence_ref"]

    def observation(self, row, event, evidence_ref=None):
        fields = {
            k: row.get(v)
            for k, v in {
                "title": "title",
                "goods_url": "link",
                "seller_id": "seller_id",
                "sales": "sales",
                "price": "price",
            }.items()
        }
        # A small approximate bucket cannot prove that the item is below ten.
        if (
            fields["sales"] is not None
            and row.get("sales_precision") == "approximate"
            and int(fields["sales"]) < 10
        ):
            fields["sales"] = None
        payload = self.lease.shard["payload_json"]
        raw = {
            k: row[v]
            for k, v in {"sales": "sales_text", "price": "price_text"}.items()
            if row.get(v)
        }
        return {
            "observation_key": digest([event["event_id"], row["goods_id"], "list"]),
            "entity_type": "goods",
            "entity_platform_id": row["goods_id"],
            "collector_type": "app_capture",
            "origin": self.origin(event),
            "observed_at": event["captured_at"],
            "parser_version": event["payload"]["parser_version"],
            "fields": fields,
            "raw_text": raw,
            "precision": {
                "sales": row.get("sales_precision", "exact")
                if fields["sales"] is not None
                else "missing",
                "price": "exact" if fields["price"] is not None else "missing",
            },
            "source": {
                "source_type": "keyword_search",
                "source_ref": str(payload["keyword_id"]),
                "keyword_id": payload["keyword_id"],
                "sort_type": payload.get("sort_type", "general"),
            },
            "evidence_ref": evidence_ref,
        }

    def skip(self, row, event):
        return {
            "result_key": digest([str(self.lease.shard["id"]), row["goods_id"], "low_sales"]),
            "target_id": row["goods_id"],
            "outcome": "skip",
            "reason": "low_sales",
            "origin": self.origin(event),
            "observed_at": event["captured_at"],
        }

    def publish(self, observations=(), results=(), ack=None):
        self.lease.check()
        if not observations and not results:
            self.checkpoint()
            if ack:
                ack()
            return None
        items = [("observation", o) for o in observations] + [("result", r) for r in results]
        keys = []
        # Freeze all sub-batches before acknowledging a captured page.
        for index, offset in enumerate(range(0, len(items), 50)):
            group = items[offset : offset + 50]
            body = {
                "producer_name": "mobile-collector",
                "producer_version": "0.1.0",
                "agent_id": self.lease.agent_id,
                "task_id": str(self.lease.shard["task_id"]),
                "shard_id": str(self.lease.shard["id"]),
                "attempt_id": str(self.lease.shard["attempt_id"]),
                "lease_token": self.lease.shard["lease_token"],
                "idempotency_key": str(uuid4()),
                "checkpoint_revision": self.revision + index,
                "observations": [v for kind, v in group if kind == "observation"],
                "results": [v for kind, v in group if kind == "result"],
                "checkpoint": {"device_id": self.device_id, "handler_state": self.state},
            }
            body = Batch.model_validate(body).model_dump(mode="json")
            self.box.enqueue(body)
            keys.append(body["idempotency_key"])
        self.save()
        if ack:
            ack()
        receipt = None
        for key in keys:
            self.lease.check()
            receipt = self.box.upload_once(self.center.http)
            if (
                not receipt
                or receipt.get("status") != "committed"
                or receipt.get("idempotency_key") != key
            ):
                raise CoreError(
                    (receipt or {}).get("code", "UPLOAD_TIMEOUT"), "technical", retryable=True
                )
            self.revision = receipt["checkpoint_revision"]
            self.state.update(last_committed_batch_key=key,
                              last_committed_at=receipt.get("committed_at"),
                              last_receipt_id=receipt.get("receipt_id"))
            self.save()
        live = self.lease.poll()
        self.confirmed = set(live["checkpoint_json"].get("confirmed_ids", []))
        self.sync_deduplicated(live["checkpoint_json"])
        self.state["qualified_confirmed"] = len(self.confirmed)
        self.state["confirmed_ids"] = sorted(self.confirmed)
        self.state["ingest_totals"] = live.get("ingest_totals", {})
        self.save()
        return receipt
