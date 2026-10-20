"""Request-time attribution. No UI actions, task writes or database dependencies."""

import threading
import time
import uuid
from dataclasses import dataclass, field

from .models import CaptureError, Context, Page, Request, canonical, digest, valid_time


@dataclass(frozen=True)
class Stamp:
    context: Context
    instance_id: str
    session_id: str
    generation: int
    request_id: str
    sequence: int
    request: Request
    phase: str
    boundary_sequence: int | None
    origin: str

    def public(self):
        result = {
            **self.context.public(),
            "sidecar_instance_id": self.instance_id,
            "capture_session_id": self.session_id,
            "generation": self.generation,
            "request_id": self.request_id,
            "request_sequence": self.sequence,
            "request_started_at": self.request.started_at,
            "request_phase": self.phase,
            "request_url": self.request.safe_url,
            "request_sort": self.request.params.get("sort"),
            "search_id": self.request.params.get("search_id"),
            "page": self.request.params.get("page"),
            "page_origin": self.origin,
        }
        if self.context.page_type == "shop_detail":
            for key in ("search_id", "request_sort"):
                result.pop(key, None)
            result.update(
                kind=self.request.params.get("kind"),
                seller_id=self.request.params.get("seller_id"),
                platform_page=self.request.params.get("platform_page"),
                observed_sort=self.request.params.get("observed_sort"),
            )
        return result

    @property
    def page_key(self):
        p = self.request.params
        if self.context.page_type == "shop_detail":
            return digest(
                {
                    "session": self.session_id,
                    "generation": self.generation,
                    "device": self.context.device_id,
                    "shard": self.context.shard_id,
                    "seller_id": p.get("seller_id"),
                    "kind": p.get("kind"),
                    "page": p.get("page"),
                }
            )
        return digest(
            {
                "session": self.session_id,
                "generation": self.generation,
                "device": self.context.device_id,
                "shard": self.context.shard_id,
                "search": p.get("search_id"),
                "sort": p.get("sort"),
                "page": p.get("page"),
            }
        )


@dataclass(frozen=True)
class Delivery:
    stamp: Stamp | None
    page: Page | None
    disposition: str
    reason: str | None = None
    failure: dict | None = field(default=None, kw_only=True)


@dataclass
class Session:
    context: Context
    session_id: str
    generation: int
    started_at: float
    restore: bool
    boundary_sequence: int | None
    boundary_at: float | None
    state: str = "PREPARING"
    bound_search: str | None = None
    latest_search: str | None = None
    candidates: list = field(default_factory=list)
    seen: dict = field(default_factory=dict)
    last_error: str | None = None
    failure: dict | None = None
    prepare_until: float | None = None


class Coordinator:
    def __init__(
        self,
        lease_valid,
        *,
        clock=time.time,
        monotonic=time.monotonic,
        candidate_ttl=15,
        candidate_pages=8,
        candidate_rows=2000,
        candidate_bytes=4 * 1024 * 1024,
        max_pages=4096,
    ):
        self.lease_valid = lease_valid
        self.clock, self.monotonic = clock, monotonic
        self.ttl, self.page_limit, self.row_limit = candidate_ttl, candidate_pages, candidate_rows
        self.byte_limit, self.max_pages = candidate_bytes, max_pages
        self.instance_id = str(uuid.uuid4())
        self.sessions, self.generations = {}, {}
        self.sequence = 0
        self.lock = threading.RLock()

    def begin(self, context, *, restore=False, generation_base=0, prepare_seconds=None):
        with self.lock:
            if not self.lease_valid(context):
                raise CaptureError("lease_invalid", "conflict")
            self.close(context.device_id)
            if type(generation_base) is not int or not 0 <= generation_base < 2**63 - 1:
                raise CaptureError("invalid_context", "validation")
            generation = max(self.generations.get(context.device_id, 0), generation_base) + 1
            self.generations[context.device_id] = generation
            now = self.clock()
            session = Session(
                context,
                str(uuid.uuid4()),
                generation,
                now,
                restore,
                None if restore else self.sequence,
                None if restore else now,
            )
            if prepare_seconds is not None:
                if not valid_time(prepare_seconds) or not 0 < prepare_seconds <= 600:
                    raise CaptureError("invalid_prepare_scope", "validation")
                session.prepare_until = self.monotonic() + prepare_seconds
            self.sessions[context.device_id] = session
            return {
                "capture_session_id": session.session_id,
                "generation": generation,
                "sidecar_instance_id": self.instance_id,
                "device_id": context.device_id,
            }

    def close(self, device_id, reason=None):
        with self.lock:
            session = self.sessions.get(device_id)
            if session:
                session.state = "CLOSED"
                session.last_error = reason
                session.candidates.clear()

    def request(self, device_id, request, *, origin="unknown"):
        with self.lock:
            session = self.sessions.get(device_id)
            if not session or session.state not in {"PREPARING", "PROBING", "ACTIVE"}:
                return None
            if not self.lease_valid(session.context):
                self.close(device_id, "CAPTURE_LEASE_INVALID")
                return None
            if origin not in {"fresh", "prefetch", "unknown"}:
                raise CaptureError("invalid_origin", "validation")
            if (
                request is None
                or not request.metadata_valid
                or not valid_time(request.started_at)
                or request.started_at < session.started_at
            ):
                return None
            p = request.params
            self.sequence += 1
            matching = session.context.matches(request)
            phase = session.state
            if not matching:
                if phase == "ACTIVE":
                    session.failure = {"kind": "search_scope", "keyword_matches": False,
                                       "page": p["page"], "origin": origin}
                    self.close(device_id, "CAPTURE_SEARCH_CONFLICT")
                phase = "OTHER_SEARCH"
            elif phase == "ACTIVE" and session.context.scope_key(request) != session.bound_search:
                session.failure = {"kind": "search_scope", "keyword_matches": True,
                                   "search_matches": False, "page": p["page"], "origin": origin}
                self.close(device_id, "CAPTURE_SEARCH_CONFLICT")
                phase = "OTHER_SEARCH"
            if (
                matching
                and phase == "PREPARING"
                and session.boundary_sequence is not None
                and p["page"] == "1"
            ):
                session.latest_search = session.context.scope_key(request)
            if session.boundary_sequence is None:
                origin = "restore_skip"
            elif phase == "PREPARING" and origin == "fresh":
                origin = "preparation_candidate"
            return Stamp(
                session.context,
                self.instance_id,
                session.session_id,
                session.generation,
                str(uuid.uuid4()),
                self.sequence,
                request,
                phase,
                session.boundary_sequence,
                origin,
            )

    def current(self, stamp):
        if stamp is None:
            return False
        with self.lock:
            s = self.sessions.get(stamp.context.device_id)
            return bool(
                s
                and s.state in {"PREPARING", "PROBING", "ACTIVE"}
                and stamp.instance_id == self.instance_id
                and stamp.session_id == s.session_id
                and stamp.generation == s.generation
                and stamp.context == s.context
                and self.lease_valid(s.context)
                and (s.state == "ACTIVE" or s.prepare_until is None
                     or self.monotonic() <= s.prepare_until)
            )

    def confirm_position(self, device_id, session_id):
        with self.lock:
            s = self.sessions.get(device_id)
            if (
                not s
                or s.session_id != session_id
                or s.state != "PREPARING"
                or not self.lease_valid(s.context)
            ):
                raise CaptureError("position_invalid", "conflict")
            if s.prepare_until is not None and self.monotonic() > s.prepare_until:
                self.close(device_id, "CAPTURE_PREPARE_TIMEOUT")
                raise CaptureError("prepare_timeout")
            if s.restore:
                s.boundary_sequence, s.boundary_at = self.sequence, self.clock()
            s.state = "PROBING"
            return self._promote(s)

    def response(self, stamp, page):
        with self.lock:
            if stamp is None:
                return [Delivery(None, None, "unowned", "CAPTURE_UNOWNED")]
            if not self.current(stamp):
                return [Delivery(stamp, None, "stale", "CAPTURE_STALE_GENERATION")]
            s = self.sessions[stamp.context.device_id]
            if stamp.phase == "OTHER_SEARCH":
                return [Delivery(stamp, None, "conflict", "CAPTURE_SEARCH_CONFLICT")]
            if (
                stamp.boundary_sequence is None
                or s.boundary_sequence is None
                or stamp.sequence <= s.boundary_sequence
                or stamp.request.started_at < s.boundary_at
            ):
                return [Delivery(stamp, None, "unowned", "CAPTURE_RESTORE_SKIP")]
            if not page.accepted:
                s.failure = getattr(page, "failure", None)
                self.close(s.context.device_id, page.error)
                return [Delivery(stamp, None, "conflict", page.error or "CAPTURE_PARSE_FAILED", failure=getattr(page, "failure", None))]
            if s.state == "PREPARING" or (
                s.state == "PROBING" and not s.restore and stamp.request.params["page"] != "1"
            ):
                now = self.monotonic()
                expired = self._expire(s, now)
                size = len(canonical(page.public()))
                if (
                    len(s.candidates) >= self.page_limit
                    or size + sum(x[3] for x in s.candidates) > self.byte_limit
                    or len(page.goods) + sum(len(x[2].goods) for x in s.candidates) > self.row_limit
                ):
                    self.close(s.context.device_id, "CAPTURE_CANDIDATE_BUDGET")
                    return expired + [Delivery(stamp, None, "conflict", "CAPTURE_CANDIDATE_BUDGET")]
                s.candidates.append((now, stamp, page, size))
                return expired
            return [self._deliver(s, stamp, page)] + self._promote(s)

    def _expire(self, s, now):
        def valid(item):
            age = now - item[0]
            if s.state in {"PREPARING", "PROBING"} and s.prepare_until is not None:
                return age >= 0 and now <= s.prepare_until
            return 0 <= age <= self.ttl
        expired = [Delivery(stamp, None, "unowned", "CAPTURE_CANDIDATE_EXPIRED")
                   for item in s.candidates if not valid(item)
                   for _, stamp, _, _ in [item]]
        s.candidates[:] = [item for item in s.candidates if valid(item)]
        return expired

    def _promote(self, s):
        output = self._expire(s, self.monotonic())
        candidates, s.candidates = s.candidates, []
        for item in sorted(
            candidates, key=lambda x: (int(x[1].request.params["page"]), x[1].sequence)
        ):
            _, stamp, page, _ = item
            if not self.current(stamp):
                output.append(Delivery(stamp, None, "stale", "CAPTURE_STALE_GENERATION"))
            elif s.latest_search and stamp.context.scope_key(stamp.request) != s.latest_search:
                output.append(Delivery(stamp, None, "stale", "CAPTURE_SUPERSEDED_SEARCH"))
            elif s.state == "PROBING" and not s.restore and stamp.request.params["page"] != "1":
                s.candidates.append(item)
            else:
                output.append(self._deliver(s, stamp, page))
        return output

    def _deliver(self, s, stamp, page):
        search = stamp.context.scope_key(stamp.request)
        if s.bound_search and s.bound_search != search:
            self.close(s.context.device_id, "CAPTURE_SEARCH_CONFLICT")
            return Delivery(stamp, None, "conflict", "CAPTURE_SEARCH_CONFLICT")
        s.bound_search, s.state = search, "ACTIVE"
        fingerprint = digest([g.public() for g in page.goods])
        old = s.seen.get(stamp.page_key)
        if old:
            if old != fingerprint:
                self.close(s.context.device_id, "CAPTURE_PAGE_CONFLICT")
                return Delivery(stamp, None, "conflict", "CAPTURE_PAGE_CONFLICT")
            return Delivery(stamp, None, "current", "CAPTURE_DUPLICATE_PAGE")
        if len(s.seen) >= self.max_pages:
            self.close(s.context.device_id, "CAPTURE_PAGE_BUDGET")
            return Delivery(stamp, None, "conflict", "CAPTURE_PAGE_BUDGET")
        s.seen[stamp.page_key] = fingerprint
        return Delivery(stamp, page, "current")

    def status(self, device_id):
        with self.lock:
            s = self.sessions.get(device_id)
            if not s:
                return {
                    "session_status": "CLOSED",
                    "session_ready": False,
                    "protocol_eof": "unknown",
                }
            if s.state != "CLOSED" and not self.lease_valid(s.context):
                self.close(device_id, "CAPTURE_LEASE_INVALID")
            return {
                **s.context.public(),
                "capture_session_id": s.session_id,
                "generation": s.generation,
                "sidecar_instance_id": self.instance_id,
                "session_status": s.state,
                "bound": s.bound_search is not None,
                "session_ready": s.state == "ACTIVE",
                "candidate_pages": len(s.candidates),
                "last_error": s.last_error,
                **({"failure": s.failure} if s.failure else {}),
                "protocol_eof": "unknown",
            }
