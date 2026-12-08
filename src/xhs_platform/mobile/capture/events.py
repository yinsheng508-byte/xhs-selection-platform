"""Bounded event delivery and redacted response evidence. ACK is not a DB receipt."""

import copy
import hashlib
import threading
import time
import uuid
from collections import OrderedDict, deque
from datetime import UTC, datetime, timedelta

from .models import VERSION, CaptureError, canonical, utc_now
from .proxy import atomic_json, private_directory


class Evidence:
    def __init__(self, root):
        self.root = private_directory(root)

    def write(self, delivery, *, body=None):
        stamp, page = delivery.stamp, delivery.page
        device = stamp.context.device_id if stamp else "unowned"
        session = stamp.session_id if stamp else "unowned"
        folder = private_directory(
            self.root / hashlib.sha256(device.encode()).hexdigest()[:16] / session
        )
        kind = "metadata_only"
        projection = None
        if body is not None and page and page.accepted:
            # Whitelist by construction, never dump unknown platform fields or remote msg.
            projection = {"success": True, "code": 0, "data": {"module": {"data": []}}}
            for g in page.goods:
                content = {
                    "id": g.goods_id,
                    "title": g.title,
                    "price_info": {"price": g.price},
                    "vendor": {"vendor_name": g.vendor_name},
                    "tag_strategy_map": {"after_price": []},
                }
                if g.identity_evidence is not None:
                    content["identity_evidence"] = g.identity_evidence
                if g.sales_text is not None:
                    content["tag_strategy_map"]["after_price"] = [
                        {"type": "sold", "tag_content": {"content": g.sales_text}}
                    ]
                projection["data"]["module"]["data"].append({"content": content})
            if getattr(page, "shop", None):
                projection["shop"] = page.shop
            kind = "normalized_response_projection"
        captured = datetime.now(UTC)
        days = (
            7 if delivery.disposition in {"current", "candidate"} and page and page.accepted else 30
        )
        payload = {
            "kind": kind,
            "request": stamp.public() if stamp else None,
            "disposition": delivery.disposition,
            "reason": delivery.reason,
            **({"failure": delivery.failure} if delivery.failure else {}),
            "body": projection,
            "body_withheld": projection is None,
            "replayable": False,
            "normalization": "prices converted to decimal strings; optional fields removed",
            "omitted": [
                "headers",
                "request_body",
                "unknown_body_fields",
                "signatures",
                "remote_msg",
            ],
            "redaction_version": "capture-whitelist-identity-2",
        }
        path = folder / (str(uuid.uuid4()) + ".json")
        try:
            atomic_json(path, payload)
            record = {
                "relative_path": path.relative_to(self.root).as_posix(),
                "kind": kind,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size_bytes": path.stat().st_size,
                "captured_at": captured.isoformat(),
                "delete_after": (captured + timedelta(days=days)).isoformat(),
                "task_id": stamp.context.task_id if stamp else None,
                "parser_version": page.parser_version if page else None,
                "redaction_version": "capture-whitelist-identity-2",
                "replayable": False,
            }
            atomic_json(path.with_suffix(".manifest.json"), record)
            return record
        except OSError:
            raise CaptureError("evidence_write_failed") from None


class EventBuffer:
    def __init__(
        self,
        coordinator,
        *,
        max_events=256,
        max_bytes=4 * 1024 * 1024,
        ttl=60,
        monotonic=time.monotonic,
    ):
        self.coordinator = coordinator
        self.max_events, self.max_bytes, self.ttl = max_events, max_bytes, ttl
        self.monotonic = monotonic
        self.pending = OrderedDict()
        self.acked = deque(maxlen=512)
        self.diagnostics = deque(maxlen=128)
        self.sequence = 0
        self.byte_count = 0
        self.lock = threading.RLock()

    def record(self, delivery, evidence_ref=None):
        with self.lock:
            stamp, page = delivery.stamp, delivery.page
            event = {
                "contract_version": VERSION,
                "producer_name": "capture-adapter",
                "producer_version": "0.1.0",
                "event_id": str(uuid.uuid4()),
                "captured_at": utc_now(),
                "attribution_status": delivery.disposition,
                "event_type": (
                    getattr(
                        page,
                        "event_type",
                        "shop_metadata" if getattr(page, "shop", None) else "goods_list_parsed",
                    )
                    if page
                    else "capture_diagnostic"
                ),
                "context": stamp.public() if stamp else None,
                "request_page_key": stamp.page_key if stamp else None,
                "payload": page.public() if page else None,
                "stop_rule_eligible": bool(
                    page
                    and page.accepted
                    and not page.rejected_rows
                    and stamp
                    and stamp.origin in {"fresh", "preparation_candidate"}
                    and stamp.request.params.get("kind") != "header"
                ),
                "error": delivery.reason,
                **({"failure": delivery.failure} if delivery.failure else {}),
                "evidence_ref": copy.deepcopy(evidence_ref),
                "protocol_eof": "unknown",
            }
            if page is None or not self.coordinator.current(stamp):
                if page is not None:
                    event.update(
                        payload=None,
                        stop_rule_eligible=False,
                        attribution_status="stale",
                        event_type="capture_diagnostic",
                        error="CAPTURE_STALE_GENERATION",
                    )
                self.diagnostics.append(event)
                return copy.deepcopy(event)
            self._purge()
            size = len(canonical(event))
            device_records = [
                x
                for x in self.pending.values()
                if x[1].context.device_id == stamp.context.device_id
            ]
            if (
                len(device_records) >= self.max_events
                or sum(x[3] for x in device_records) + size > self.max_bytes
            ):
                self.coordinator.close(stamp.context.device_id, "CAPTURE_QUEUE_BACKPRESSURE")
                raise CaptureError("queue_backpressure")
            self.sequence += 1
            self.pending[event["event_id"]] = (event, stamp, self.monotonic(), size, self.sequence)
            self.byte_count += size
            return copy.deepcopy(event)

    def _purge(self):
        now = self.monotonic()
        for key, (_, stamp, at, size, _) in list(self.pending.items()):
            if not self.coordinator.current(stamp) or not 0 <= now - at <= self.ttl:
                self.pending.pop(key)
                self.byte_count -= size
                if self.coordinator.current(stamp):
                    self.coordinator.close(stamp.context.device_id, "CAPTURE_EVENT_EXPIRED")
                self.diagnostics.append(
                    {
                        "event_type": "capture_diagnostic",
                        "error": "CAPTURE_EVENT_DISCARDED",
                        "context": stamp.public(),
                        "payload": None,
                        "protocol_eof": "unknown",
                    }
                )

    def pull_events(self, context, *, limit=50, cursor=None):
        with self.lock:
            if type(limit) is not int or not 1 <= limit <= 100:
                raise CaptureError("invalid_limit", "validation")
            self._purge()
            status = self.coordinator.status(context.device_id)
            if (
                not self.coordinator.lease_valid(context)
                or status.get("attempt_id") != context.attempt_id
            ):
                raise CaptureError("consumer_context_invalid", "conflict")
            offset = 0
            if cursor is not None:
                if (
                    not isinstance(cursor, dict)
                    or cursor.get("session") != status.get("capture_session_id")
                    or type(cursor.get("sequence")) is not int
                ):
                    raise CaptureError("invalid_cursor", "conflict")
                offset = cursor["sequence"]
            records = [
                record
                for record in self.pending.values()
                if record[1].context == context
                and record[4] > offset
                and self.coordinator.current(record[1])
            ][:limit]
            return {
                "events": [copy.deepcopy(x[0]) for x in records],
                "next_cursor": {
                    "session": status.get("capture_session_id"),
                    "sequence": records[-1][4],
                }
                if records
                else None,
            }

    def ack(self, context, event_ids):
        with self.lock:
            if not isinstance(event_ids, list) or len(event_ids) > 100:
                raise CaptureError("invalid_ack", "validation")
            self._purge()
            records = []
            for event_id in event_ids:
                item = self.pending.get(event_id)
                if item is None:
                    if (context, event_id) not in self.acked:
                        raise CaptureError("ack_unknown", "conflict")
                elif item[1].context != context or not self.coordinator.current(item[1]):
                    raise CaptureError("ack_stale", "conflict")
                else:
                    records.append((event_id, item))
            for event_id, item in records:
                if event_id in self.pending:
                    self.pending.pop(event_id)
                    self.byte_count -= item[3]
                    self.acked.append((context, event_id))
            return {"acknowledged": len(set(event_ids)), "business_committed": False}

    def release(self, context, event_ids):
        # Pull never removes records; omitted cursor replays unacknowledged IDs.
        with self.lock:
            self._purge()
            if any(
                key not in self.pending or self.pending[key][1].context != context
                for key in event_ids
            ):
                raise CaptureError("release_unknown", "conflict")
            return {"released": len(event_ids)}

    def pending_for(self, context):
        with self.lock:
            self._purge()
            return sum(x[1].context == context for x in self.pending.values())


def capabilities(*, capture_ready, fallback_proof=False, restored=False, blocked=False):
    if blocked:
        return "hard_stop"
    if capture_ready:
        return "capture_available"
    if fallback_proof is True and restored is True:
        return "fallback_available"
    return "hard_stop"
