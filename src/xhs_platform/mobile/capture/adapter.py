"""Small in-process consumer API used by the sidecar and G03."""

import threading
from functools import wraps

from .events import EventBuffer, Evidence, capabilities
from .models import CaptureError, Page
from .parser import parse_response
from .session import Coordinator, Delivery


def synchronized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)

    return wrapped


class Adapter:
    def __init__(self, lease_valid, *, evidence_root, coordinator=None, buffer=None, parser=None):
        self.coordinator = coordinator or Coordinator(lease_valid)
        self.buffer = buffer or EventBuffer(self.coordinator)
        self.evidence = Evidence(evidence_root)
        self.parser = parser or parse_response
        self.refs = {}
        self.delivered = {}
        self.lock = threading.RLock()
        self.proxy_ready = False
        self.sidecar_alive = False
        self.restored = False

    @synchronized
    def begin(self, context, *, restore=False, generation_base=0, prepare_seconds=None):
        self.delivered.pop(context.device_id, None)
        self._forget_refs(context.device_id)
        return self.coordinator.begin(context, restore=restore, generation_base=generation_base,
                                      prepare_seconds=prepare_seconds)

    @synchronized
    def request(self, device_id, request, *, origin="unknown"):
        if request is not None and not request.metadata_valid:
            reason = "CAPTURE_INVALID_REQUEST_METADATA"
            self.close(device_id, reason)
            self.buffer.record(Delivery(None, None, "unowned", reason))
            return None
        return self.coordinator.request(device_id, request, origin=origin)

    @synchronized
    def receive(
        self, stamp, raw, *, http_status=200, content_type="application/json", encoding="identity", retry_after=None
    ):
        previous = None
        if stamp and self.coordinator.current(stamp):
            previous = self.delivered.pop(stamp.context.device_id, None)
        if stamp and stamp.context.page_type == "shop_detail":
            from xhs_platform.mobile.shops.parser import parse_response as parse_shop
            from xhs_platform.mobile.shops.profile import parse_profile_response

            parser = (parse_profile_response if stamp.request.params.get("kind") == "profile_list"
                      else parse_shop)
            page = parser(
                raw,
                stamp.context.seller_id,
                http_status,
                content_type,
                encoding,
                header=stamp.request.params.get("kind") == "header",
            )
        else:
            page = self.parser(raw, http_status, content_type, encoding)
        if http_status != 200 and isinstance(page, Page):
            from dataclasses import replace

            from .failure import metadata
            page = replace(page, failure=metadata(http_status, retry_after),
                           error="CAPTURE_RATE_LIMITED" if http_status == 429 else page.error)
        results = self.coordinator.response(stamp, page)
        if not results and stamp:
            # Candidate evidence is retained before promotion, with no business event yet.
            delivery = Delivery(stamp, page, "candidate")
            try:
                ref = self.evidence.write(delivery, body=True)
            except (OSError, CaptureError) as error:
                raise self._delivery_failure(delivery, error) from None
            self.refs[stamp.request_id] = (stamp.context.device_id, ref)
            device_refs = [
                k for k, (device, _) in self.refs.items() if device == stamp.context.device_id
            ]
            if len(device_refs) > 16:
                self.refs.pop(device_refs[0])
        output = self._emit(results, body=True)
        if (
            previous
            and results
            and all(x.reason == "CAPTURE_DUPLICATE_PAGE" for x in results)
            and self.coordinator.current(stamp)
        ):
            self.delivered[stamp.context.device_id] = previous
        return output

    @synchronized
    def confirm_position(self, device_id, session_id):
        return self._emit(self.coordinator.confirm_position(device_id, session_id), body=True)

    @synchronized
    def transport_error(self, stamp):
        page = Page(parse_status="failed", complete=False, error="CAPTURE_TRANSPORT_FAILED")
        return self._emit(self.coordinator.response(stamp, page))

    def _emit(self, deliveries, body=None):
        output = []
        valid = []
        for delivery in deliveries:
            try:
                key = delivery.stamp.request_id if delivery.stamp else None
                retained = self.refs.pop(key, None)
                reference = retained[1] if retained else self.evidence.write(delivery, body=body)
                output.append(self.buffer.record(delivery, reference))
                if delivery.page and self.coordinator.current(delivery.stamp):
                    valid.append(delivery.stamp)
            except (OSError, CaptureError) as error:
                raise self._delivery_failure(delivery, error) from None
        for stamp in valid:
            if self.coordinator.current(stamp):
                self.delivered[stamp.context.device_id] = (stamp.session_id, stamp.generation)
        return output

    def _delivery_failure(self, delivery, error):
        reason = error.code if isinstance(error, CaptureError) else "CAPTURE_EVIDENCE_WRITE_FAILED"
        if delivery.stamp:
            self.close(delivery.stamp.context.device_id, reason)
        self.buffer.record(Delivery(delivery.stamp, None, "conflict", reason))
        return CaptureError(reason.removeprefix("CAPTURE_"))

    def _forget_refs(self, device_id):
        for key, (device, _) in list(self.refs.items()):
            if device == device_id:
                self.refs.pop(key)

    @synchronized
    def close(self, device_id, reason=None):
        self.coordinator.close(device_id, reason)
        self.delivered.pop(device_id, None)
        self._forget_refs(device_id)

    def status(self, device_id, *, fallback_proof=False):
        # A diagnostic snapshot must not wait for evidence fsync under the delivery lock.
        state = self.coordinator.status(device_id)
        session = self.coordinator.sessions.get(device_id)
        queued = self.buffer.pending_for(session.context) if session else 0
        state = self.coordinator.status(device_id)
        ready = bool(
            self.sidecar_alive
            and self.proxy_ready
            and state["session_ready"]
            and self.delivered.get(device_id)
            == (state.get("capture_session_id"), state.get("generation"))
        )
        return {
            **state,
            "sidecar_alive": self.sidecar_alive,
            "proxy_ready": self.proxy_ready,
            "session_ready": ready,
            "pending_events": queued,
            "business_committed": False,
            "capability": capabilities(
                capture_ready=ready,
                fallback_proof=fallback_proof,
                restored=self.restored,
                blocked=state.get("last_error") is not None,
            ),
        }
