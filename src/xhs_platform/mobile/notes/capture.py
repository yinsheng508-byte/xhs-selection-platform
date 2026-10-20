"""Note list transport using G02 attribution, event buffering and ownership."""

import copy
import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from xhs_platform.contracts.note_detail import NoteDetail
from xhs_platform.mobile.capture.adapter import Adapter, synchronized
from xhs_platform.mobile.capture.hook import MARK, Hook
from xhs_platform.mobile.capture.models import CaptureError, Request, digest
from xhs_platform.mobile.capture.parser import DEFAULTS, _check_structure
from xhs_platform.mobile.capture.proxy import atomic_json, private_directory
from xhs_platform.mobile.capture.session import Delivery, Stamp

from .codec import decode_note
from .detail_data import cache_projection
from .models import Note, NotePage, NoteRequest
from .parser import parse_list_response
from .relations import from_widgets

DETAIL_MARK = "xhs_note_detail_stamp"
DETAIL_PATH = "/api/sns/v2/note/widgets"
DETAIL_HOSTS = frozenset({"edith.xiaohongshu.com", "edith.rnote.com"})


@dataclass(frozen=True)
class DetailRequest(Request):
    @property
    def safe_url(self):
        return "https://" + self.host + DETAIL_PATH


@dataclass(frozen=True)
class DetailStamp(Stamp):
    def public(self):
        value = super().public()
        value.update(
            page_type="note_detail",
            page=None,
            request_note_id=self.request.params["note_id"],
            request_search_id=self.request.params.get("actual_search_id"),
            attribution_basis="selected_note_in_bound_list_session",
            method="POST",
        )
        return value

    @property
    def page_key(self):
        return digest(
            {
                "session": self.session_id,
                "generation": self.generation,
                "request": self.request_id,
                "note_id": self.request.params["note_id"],
            }
        )


class NoteEvidence:
    def __init__(self, root):
        self.root = private_directory(root)

    def write(self, delivery, *, body=None):
        at = datetime.now(UTC)
        page = delivery.page
        payload = {
            "kind": "note_response_projection",
            "request": delivery.stamp.public() if delivery.stamp else None,
            "disposition": delivery.disposition,
            "reason": delivery.reason,
            "projection": page.public() if page and page.accepted and body is not None else None,
            "redaction_version": "notes-whitelist-1",
            "replayable": False,
        }
        path = self.root / (str(uuid4()) + ".json")
        atomic_json(path, payload)
        record = {
            "relative_path": path.name,
            "kind": payload["kind"],
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "size_bytes": path.stat().st_size,
            "captured_at": at.isoformat(),
            "delete_after": (at + timedelta(days=7 if page and page.accepted else 30)).isoformat(),
        }
        atomic_json(path.with_suffix(".manifest.json"), record)
        return record


class NoteAdapter(Adapter):
    def __init__(self, lease_valid, *, evidence_root, **kwargs):
        super().__init__(
            lease_valid, evidence_root=evidence_root, parser=parse_list_response, **kwargs
        )
        self.evidence = NoteEvidence(evidence_root)
        self.detail_cache = {}
        self.detail_target = None

    @synchronized
    def begin(self, context, **kwargs):
        self.detail_cache.clear()
        self.detail_target = None
        return super().begin(context, **kwargs)

    @synchronized
    def receive(self, stamp, raw, **kwargs):
        events = super().receive(stamp, raw, **kwargs)
        if stamp and self.coordinator.current(stamp) and stamp.phase != "OTHER_SEARCH":
            try:
                body = decode_note(raw, kwargs.get("encoding", "identity"))
                _check_structure(body, DEFAULTS)
                if body.get("success") is True and body.get("code") == 0:
                    at = datetime.now(UTC).isoformat()
                    for item in body.get("data", {}).get("items", []):
                        if item.get("model_type") != "note" or not isinstance(
                            item.get("note"), dict
                        ):
                            continue
                        value = cache_projection(item["note"], stamp, at)
                        if value:
                            self.detail_cache[value["verified_note_id"]] = {
                                "value": value,
                                "search_id": stamp.request.params["search_id"],
                                "session_id": stamp.session_id,
                                "generation": stamp.generation,
                            }
                    from xhs_platform.mobile.capture.models import canonical

                    while (
                        len(canonical(self.detail_cache)) > 2 * 1024 * 1024
                        or len(self.detail_cache) > 200
                    ):
                        self.detail_cache.pop(next(iter(self.detail_cache)))
            except (CaptureError, ValueError, KeyError, TypeError, AttributeError):
                pass  # Optional detail cache cannot change accepted light facts.
        return events

    @synchronized
    def select_detail(self, device_id, note_id):
        session = self.coordinator.sessions.get(device_id)
        cached = self.detail_cache.get(note_id)
        if (
            not session
            or session.state != "ACTIVE"
            or not self.coordinator.lease_valid(session.context)
        ):
            raise CaptureError("detail_scope_invalid", "conflict")
        if (
            not cached
            or cached["session_id"] != session.session_id
            or cached["generation"] != session.generation
            or cached["search_id"] != session.bound_search
        ):
            raise CaptureError("detail_source_missing", "business")
        self.detail_target = {
            "id": note_id,
            "selected_at": time.time(),
            "confirmed": False,
            "candidate": None,
        }
        return {"note_id": note_id, "source_available": True}

    @synchronized
    def detail_request(self, device_id, url, started_at, method, body=None):
        p = urlsplit(url)
        if (
            p.scheme != "https"
            or p.hostname not in DETAIL_HOSTS
            or p.path != DETAIL_PATH
            or method != "POST"
            or p.port not in (None, 443)
            or p.username
            or p.password
        ):
            return None
        if not isinstance(body, dict) or not isinstance(body.get("note_id"), str):
            return None
        ids = [body["note_id"]]
        target = self.detail_target
        session = self.coordinator.sessions.get(device_id)
        if (
            not target
            or len(ids) != 1
            or ids[0] != target["id"]
            or started_at < target["selected_at"]
            or not session
            or session.state != "ACTIVE"
            or not self.coordinator.lease_valid(session.context)
        ):
            return None
        self.coordinator.sequence += 1
        request = DetailRequest(
            tuple(
                sorted(
                    {
                        "keyword": session.context.keyword,
                        "sort": "",
                        "search_id": session.bound_search,
                        "page": "1",
                        "note_id": ids[0],
                        "actual_search_id": body.get("search_id")
                        if isinstance(body.get("search_id"), str)
                        else "",
                    }.items()
                )
            ),
            started_at,
            host=p.hostname,
        )
        return DetailStamp(
            session.context,
            self.coordinator.instance_id,
            session.session_id,
            session.generation,
            str(uuid4()),
            self.coordinator.sequence,
            request,
            "ACTIVE",
            session.boundary_sequence,
            "unknown",
        )

    @synchronized
    def receive_detail(self, stamp, raw, **kwargs):
        if (
            not self.coordinator.current(stamp)
            or not self.detail_target
            or stamp.request.params["note_id"] != self.detail_target["id"]
        ):
            return []
        try:
            if kwargs.get("http_status", 200) != 200:
                raise CaptureError("detail_http_failed")
            body = decode_note(raw, kwargs.get("encoding", "identity"))
            _check_structure(body, DEFAULTS)
            if (
                body.get("success") is not True
                or body.get("code") != 0
                or not isinstance(body.get("data"), dict)
            ):
                raise CaptureError("detail_business_failed", "business")
            value = copy.deepcopy(self.detail_cache[self.detail_target["id"]]["value"])
            value["detail_verified_at"] = datetime.now(UTC).isoformat()
            value["goods_relations"] += from_widgets(body["data"])
            value = NoteDetail.model_validate(value).model_dump(mode="json")
            note = Note(self.detail_target["id"], {"detail_level": "detail", "note_detail": value})
            page = NotePage(
                (note,),
                parser_version="notes-detail-cache-widgets-1",
                event_type="note_detail_parsed",
            )
            self.detail_target["candidate"] = Delivery(stamp, page, "current")
            return self._publish_detail()
        except (CaptureError, ValueError, KeyError) as error:
            self.detail_target["error"] = (
                error.code if isinstance(error, CaptureError) else "CAPTURE_DETAIL_INVALID"
            )
            return []

    def _publish_detail(self):
        target = self.detail_target
        if target and target["confirmed"] and target["candidate"]:
            delivery = target["candidate"]
            target["candidate"] = None
            return self._emit([delivery], body=True)
        return []

    @synchronized
    def confirm_detail(self, note_id):
        if not self.detail_target or self.detail_target["id"] != note_id:
            raise CaptureError("detail_identity_mismatch", "conflict")
        self.detail_target["confirmed"] = True
        self._publish_detail()
        return {"note_id": note_id, "error": self.detail_target.get("error")}


class NoteHook(Hook):
    def accepts(self, method, flow):
        if method != "request":
            return MARK in flow.metadata or DETAIL_MARK in flow.metadata
        parsed = urlsplit(flow.request.url)
        return ((parsed.hostname in {"so.xiaohongshu.com", "so.rnote.com"}
                 and parsed.path == "/api/sns/v10/search/notes")
                or (parsed.hostname in DETAIL_HOSTS
                    and parsed.path.startswith("/api/sns/")))

    def request(self, flow):
        req = NoteRequest.from_url(
            flow.request.url, flow.request.timestamp_start, flow.request.method
        )
        if req is not None:
            flow.metadata[MARK] = self.adapter.request(self.device_id, req, origin=self.origin)
            self.origin = "unknown"
        else:
            body = None
            parsed = urlsplit(flow.request.url)
            if (
                parsed.hostname in DETAIL_HOSTS
                and parsed.path == DETAIL_PATH
                and flow.request.method == "POST"
            ):
                raw = flow.request.raw_content or b""
                if (
                    len(raw) <= 65536
                    and "application/json" in flow.request.headers.get("content-type", "").lower()
                ):
                    try:
                        body = decode_note(raw)
                        _check_structure(body, DEFAULTS)
                    except (CaptureError, ValueError, TypeError):
                        body = None
            stamp = self.adapter.detail_request(
                self.device_id,
                flow.request.url,
                flow.request.timestamp_start,
                flow.request.method,
                body,
            )
            if stamp:
                flow.metadata[DETAIL_MARK] = stamp
            elif self.adapter.detail_target:
                parsed = urlsplit(flow.request.url)
                if parsed.hostname in DETAIL_HOSTS and parsed.path.startswith(
                    "/api/sns/"
                ):
                    self.adapter.buffer.diagnostics.append(
                        {
                            "event_type": "note_detail_transport_metadata",
                            "path": parsed.path,
                            "method": flow.request.method,
                            "query_keys": sorted(parse_qs(parsed.query).keys()),
                        }
                    )

    def response(self, flow):
        super().response(flow)
        if DETAIL_MARK in flow.metadata:
            self.adapter.receive_detail(
                flow.metadata.pop(DETAIL_MARK),
                flow.response.raw_content,
                http_status=flow.response.status_code,
                encoding=flow.response.headers.get("content-encoding", "identity"),
            )
