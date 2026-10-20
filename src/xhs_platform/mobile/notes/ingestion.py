"""Notes use the same durable outbox and fenced center receipts as goods."""

from xhs_platform.contracts.core import digest
from xhs_platform.mobile.goods.ingestion import Publisher


class NotePublisher(Publisher):
    def observation(self, row, event, evidence_ref=None):
        payload = self.lease.shard["payload_json"]
        return {
            "observation_key": digest([event["event_id"], row["note_id"], "list"]),
            "entity_type": "note",
            "entity_platform_id": row["note_id"],
            "collector_type": "app_capture",
            "origin": self.origin(event),
            "observed_at": event["captured_at"],
            "parser_version": event["payload"]["parser_version"],
            "fields": row["fields"],
            "raw_text": row.get("raw_text", {}),
            "precision": row.get("precision", {}),
            "source": {
                "source_type": "keyword_search",
                "source_ref": str(payload["keyword_id"]),
                "keyword_id": payload["keyword_id"],
                "sort_type": "general",
            },
            "evidence_ref": evidence_ref,
        }

    def publish(self, observations=(), results=(), ack=None):
        receipt = super().publish(observations, results, ack)
        self.state.pop("qualified_confirmed", None)
        self.state["list_confirmed_unique"] = len(self.confirmed)
        self.save()
        return receipt
