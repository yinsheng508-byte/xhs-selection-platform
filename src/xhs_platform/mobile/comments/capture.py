"""Exact note/cursor attribution over normal App traffic, without search assumptions."""

import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

from xhs_platform.mobile.capture.adapter import Adapter, synchronized
from xhs_platform.mobile.capture.hook import MARK, Hook
from xhs_platform.mobile.capture.models import CaptureError, digest, text
from xhs_platform.mobile.capture.session import Delivery
from xhs_platform.mobile.notes.capture import NoteEvidence

from .parser import fingerprint, parse_response

PATHS = {
    "/api/sns/v5/note/comment/list": "roots",
    "/api/sns/v3/note/comment/sub_comments": "replies",
}


@dataclass(frozen=True)
class CommentContext:
    agent_id: str
    device_id: str
    task_id: str
    shard_id: str
    attempt_id: str
    note_id: str
    page_type: str = "note_comments"
    lease_token: str = ""

    def __post_init__(self):
        if self.page_type != "note_comments" or any(
            not text(getattr(self, k), 256)
            for k in ("agent_id", "device_id", "task_id", "shard_id", "attempt_id", "note_id")
        ):
            raise CaptureError("invalid_context", "validation")

    def public(self):
        return {k: v for k, v in asdict(self).items() if k != "lease_token"}


@dataclass(frozen=True)
class Request:
    note_id: str
    kind: str
    root_id: str | None
    cursor: str | None
    started_at: float
    transport_host: str = "edith.xiaohongshu.com"

    @property
    def params(self):
        return {"note_id": self.note_id, "root_id": self.root_id, "kind": self.kind}

    @classmethod
    def from_url(cls, url, started_at, method):
        p = urlsplit(url)
        if (
            p.scheme != "https"
            or p.hostname not in ("edith.xiaohongshu.com", "edith.rnote.com")
            or p.path not in PATHS
            or method != "GET"
            or p.port not in (None, 443)
            or p.username
            or p.password
        ):
            return None
        pairs = [
            (k, v)
            for k, v in parse_qsl(p.query, max_num_fields=100)
            if k in {"note_id", "comment_id", "start"}
        ]
        q = dict(pairs)
        kind = PATHS[p.path]
        if (
            len(q) != len(pairs)
            or not text(q.get("note_id"), 256)
            or (kind == "replies" and not text(q.get("comment_id"), 256))
        ):
            return None
        return cls(
            q["note_id"], kind, q.get("comment_id"), q.get("start") or None, started_at, p.hostname
        )


@dataclass(frozen=True)
class Stamp:
    context: CommentContext
    session_id: str
    generation: int
    request_id: str
    request: Request
    origin: str = "fresh"

    @property
    def page_key(self):
        return digest(
            [
                self.session_id,
                self.generation,
                self.request_id,
                self.request.note_id,
                self.request.kind,
                fingerprint(self.request.cursor),
            ]
        )

    def public(self):
        return self.context.public() | {
            "capture_session_id": self.session_id,
            "generation": self.generation,
            "request_id": self.request_id,
            "request_cursor": fingerprint(self.request.cursor),
            "root_comment_id": self.request.root_id,
            "kind": self.request.kind,
            "transport_host": self.request.transport_host,
        }


@dataclass(frozen=True)
class Page:
    value: object
    parser_version: str = "app-comments-1"
    event_type: str = "note_comments_parsed"
    accepted: bool = True
    rejected_rows: int = 0

    def public(self):
        return {
            "comment_page": self.value.model_dump(mode="json"),
            "parser_version": self.parser_version,
            "parse_status": "success",
            "page_complete": True,
        }


class Coordinator:
    def __init__(self, lease_valid):
        self.lease_valid = lease_valid
        self.instance_id = str(uuid4())
        self.context = None
        self.session_id = None
        self.generation = 0
        self.active = False
        self.confirmed = False
        self.last_error = None
        self.started_at = 0

    def begin(self, context, *, generation_base=0, **_):
        self.context = context
        self.session_id = str(uuid4())
        self.generation = max(self.generation, generation_base) + 1
        self.started_at = time.time()
        self.active, self.confirmed, self.last_error = True, False, None
        return self.status(context.device_id)

    def current(self, stamp):
        return bool(
            stamp
            and self.active
            and stamp.context == self.context
            and stamp.session_id == self.session_id
            and stamp.generation == self.generation
            and self.lease_valid(stamp.context)
        )

    def close(self, device_id, reason=None):
        if self.context and self.context.device_id == device_id:
            self.active = False
            self.last_error = reason

    def status(self, device_id):
        return {
            "capture_session_id": self.session_id,
            "generation": self.generation,
            "attempt_id": self.context.attempt_id if self.context else None,
            "session_status": "ACTIVE"
            if self.active and self.confirmed
            else "PROBING"
            if self.active
            else "CLOSED",
            "session_ready": self.active and self.confirmed,
            "last_error": self.last_error,
        }


class CommentAdapter(Adapter):
    def __init__(self, lease_valid, *, evidence_root, **_):
        coord = Coordinator(lease_valid)
        super().__init__(lease_valid, evidence_root=evidence_root, coordinator=coord)
        self.evidence = NoteEvidence(evidence_root)
        self.candidates = []

    @synchronized
    def begin(self, context, **kwargs):
        self.candidates.clear()
        return super().begin(context, **kwargs)

    @synchronized
    def request(self, device_id, request, **_):
        c = self.coordinator
        if (
            not c.active
            or not c.lease_valid(c.context)
            or request.note_id != c.context.note_id
            or request.started_at < c.started_at
        ):
            return None
        return Stamp(c.context, c.session_id, c.generation, str(uuid4()), request)

    @synchronized
    def receive(self, stamp, raw, *, http_status=200, encoding="identity", **_):
        c = self.coordinator
        if not c.current(stamp):
            return []
        try:
            pages = parse_response(
                raw,
                stamp.request.note_id,
                kind=stamp.request.kind,
                root=stamp.request.root_id,
                cursor=stamp.request.cursor,
                page_key=stamp.page_key,
                status=http_status,
                encoding=encoding,
            )
            deliveries = [Delivery(stamp, Page(p), "current") for p in pages]
            if not c.confirmed:
                if len(self.candidates) + len(deliveries) > 32:
                    raise CaptureError("queue_backpressure")
                self.candidates.extend(deliveries)
                return []
            return self._emit(deliveries, body=True)
        except (CaptureError, ValueError, TypeError, KeyError) as error:
            code = error.code if isinstance(error, CaptureError) else "CAPTURE_COMMENT_PAGE_INVALID"
            category = error.category if isinstance(error, CaptureError) else "technical"
            self.close(stamp.context.device_id, code)
            self.coordinator.last_error = {"code": code, "category": category}
            return []

    @synchronized
    def confirm_position(self, device_id, session_id):
        c = self.coordinator
        if isinstance(c.last_error, dict):
            raise CaptureError(
                c.last_error["code"].removeprefix("CAPTURE_"), c.last_error["category"]
            )
        if not c.active:
            raise CaptureError("comment_session_inactive", "conflict")
        if c.session_id != session_id:
            raise CaptureError("comment_session_mismatch", "conflict")
        if c.context.device_id != device_id:
            raise CaptureError("comment_device_mismatch", "conflict")
        if not c.lease_valid(c.context):
            raise CaptureError("comment_lease_invalid", "conflict")
        c.confirmed = True
        candidates, self.candidates = self.candidates, []
        self._emit(candidates, body=True)
        return {"confirmed": True}

    @synchronized
    def status(self, device_id, **_):
        return self.coordinator.status(device_id) | {
            "pending_events": len(self.buffer.pending),
            "sidecar_alive": self.sidecar_alive,
            "proxy_ready": self.proxy_ready,
        }

    @synchronized
    def transport_error(self, stamp):
        if self.coordinator.current(stamp):
            # The native App can cancel a duplicate request while a valid page is
            # in flight. A missing response never proves EOF or revokes ownership.
            self.buffer.diagnostics.append(
                {
                    "event_type": "comment_transport_error",
                    "code": "CAPTURE_TRANSPORT_FAILED",
                    "context": stamp.public(),
                }
            )
        return []


class CommentHook(Hook):
    def accepts(self, method, flow):
        if method != "request":
            return MARK in flow.metadata
        return Request.from_url(flow.request.url, flow.request.timestamp_start,
                                flow.request.method) is not None

    def request(self, flow):
        req = Request.from_url(flow.request.url, flow.request.timestamp_start, flow.request.method)
        if req:
            stamp = self.adapter.request(self.device_id, req)
            if stamp:
                flow.metadata[MARK] = stamp
