"""Byte-bounded original packets; capture ACK follows durable local enqueue."""

from uuid import uuid4

from xhs_platform.contracts.batch import Batch
from xhs_platform.contracts.core import CoreError, canonical, digest
from xhs_platform.mobile.goods.ingestion import Publisher


class CommentPublisher(Publisher):
    def validate_event(self, event, binding):
        stamp = event.get("context") or {}
        for key, value in {
            "agent_id": self.lease.agent_id,
            "device_id": self.device_id,
            "task_id": str(self.lease.shard["task_id"]),
            "shard_id": str(self.lease.shard["id"]),
            "attempt_id": str(self.lease.shard["attempt_id"]),
            "capture_session_id": binding["capture_session_id"],
            "generation": binding["generation"],
        }.items():
            if stamp.get(key) != value:
                raise CoreError("ATTRIBUTION_MISMATCH")
        if (
            event.get("attribution_status") != "current"
            or event.get("event_type") != "note_comments_parsed"
            or not event.get("request_page_key")
        ):
            raise CoreError("ATTRIBUTION_MISMATCH")
        page = event.get("payload", {}).get("comment_page", {})
        if (
            page.get("note_id") != self.state.get("active_note_id")
            or stamp.get("note_id") != page.get("note_id")
            or page.get("transport_page_key") != event["request_page_key"]
        ):
            raise CoreError("COMMENT_TARGET_MISMATCH")

    def observation(self, page, event, evidence_ref=None):
        payload = self.lease.shard["payload_json"]
        source = (
            {
                "source_type": "keyword_search",
                "source_ref": str(payload["keyword_id"]),
                "keyword_id": payload["keyword_id"],
                "sort_type": "general",
            }
            if payload.get("keyword_id")
            else {"source_type": "user_input", "source_ref": page["note_id"]}
        )
        return {
            "observation_key": digest([event["request_page_key"], page["chunk_index"]]),
            "entity_type": "note",
            "entity_platform_id": page["note_id"],
            "collector_type": "app_capture",
            "origin": self.origin(event),
            "observed_at": event["captured_at"],
            "parser_version": page["parser_version"],
            "fields": {"note_comment_page": page},
            "source": source,
            "evidence_ref": evidence_ref,
        }

    def publish(self, observations=(), results=(), ack=None):
        self.lease.check()
        if not observations and not results:
            self.checkpoint()
            if ack:
                ack()
            return None
        items = [("observation", o) for o in observations] + [("result", r) for r in results]

        def body(group, index):
            return {
                "producer_name": "mobile-collector",
                "producer_version": "0.1.0",
                "agent_id": self.lease.agent_id,
                "task_id": str(self.lease.shard["task_id"]),
                "shard_id": str(self.lease.shard["id"]),
                "attempt_id": str(self.lease.shard["attempt_id"]),
                "lease_token": self.lease.shard["lease_token"],
                "idempotency_key": str(uuid4()),
                "checkpoint_revision": self.revision + index,
                "observations": [v for k, v in group if k == "observation"],
                "results": [v for k, v in group if k == "result"],
                "checkpoint": {"device_id": self.device_id, "handler_state": self.state},
            }

        groups, group = [], []
        for item in items:
            if group and (
                len(group) >= 100
                or len(canonical(body(group + [item], len(groups))).encode()) > 1000 * 1024
            ):
                groups.append(group)
                group = []
            group.append(item)
        if group:
            groups.append(group)
        # Validate and freeze every part before removing the transport event.
        packets = [
            Batch.model_validate(body(g, i)).model_dump(mode="json") for i, g in enumerate(groups)
        ]
        for packet in packets:
            self.box.enqueue(packet)
        self.save()
        if ack:
            ack()
        receipt = None
        for packet in packets:
            self.lease.check()
            receipt = self.box.upload_once(self.center.http)
            if (
                not receipt
                or receipt.get("status") != "committed"
                or receipt.get("idempotency_key") != packet["idempotency_key"]
            ):
                raise CoreError(
                    (receipt or {}).get("code", "UPLOAD_TIMEOUT"), "technical", retryable=True
                )
            self.revision = receipt["checkpoint_revision"]
            self.state["last_committed_batch_key"] = packet["idempotency_key"]
            self.save()
        live = self.lease.poll()
        self.confirmed = set(live["checkpoint_json"].get("confirmed_ids", []))
        self.state["confirmed_ids"] = sorted(self.confirmed)
        self.save()
        return receipt
