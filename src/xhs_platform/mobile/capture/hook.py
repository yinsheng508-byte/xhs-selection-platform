"""mitmproxy-compatible passive hooks. No flow edits or active platform requests."""

from .models import CaptureError, Request

MARK = "xhs_platform_capture_stamp"


class Hook:
    def __init__(self, adapter, device_id):
        self.adapter, self.device_id = adapter, device_id
        self.origin = "unknown"

    def accepts(self, method, flow):
        if method != "request":
            return MARK in flow.metadata
        from urllib.parse import urlsplit
        parsed = urlsplit(flow.request.url)
        from xhs_platform.mobile.shops.models import (PROFILE_LIST, SHOP_HEADER, SHOP_HOST,
                                                       SHOP_HOSTS, SHOP_LIST, SHOP_MORE)

        from .models import PATH, SEARCH_HOSTS
        return ((parsed.hostname in SEARCH_HOSTS and parsed.path == PATH)
                or (parsed.hostname in SHOP_HOSTS and parsed.path in {SHOP_LIST, SHOP_HEADER, SHOP_MORE})
                or (parsed.hostname == SHOP_HOST and parsed.path == PROFILE_LIST))

    def request(self, flow):
        session = self.adapter.coordinator.sessions.get(self.device_id)
        if session and session.context.page_type == "shop_detail":
            from xhs_platform.mobile.shops.models import PROFILE_LIST, ProfileShopRequest, ShopRequest
            from urllib.parse import urlsplit

            if urlsplit(flow.request.url).path == PROFILE_LIST:
                req = ProfileShopRequest.from_flow(
                    flow.request.url, flow.request.timestamp_start,
                    flow.request.method, session.context,
                )
            else:
                req = ShopRequest.from_flow(
                    flow.request.url, flow.request.timestamp_start,
                    flow.request.method, flow.request.content or b"",
                )
        else:
            req = Request.from_url(
                flow.request.url, flow.request.timestamp_start, flow.request.method
            )
        if req is None:
            return
        flow.metadata[MARK] = self.adapter.request(self.device_id, req, origin=self.origin)
        self.origin = "unknown"  # An action hint covers at most one request, not all preloads.

    def response(self, flow):
        if MARK not in flow.metadata:
            return
        stamp = flow.metadata.pop(MARK)
        try:
            self.adapter.receive(
                stamp,
                flow.response.raw_content,
                http_status=flow.response.status_code,
                content_type=flow.response.headers.get("content-type", ""),
                encoding=flow.response.headers.get("content-encoding", "identity"),
                retry_after=flow.response.headers.get("retry-after"),
            )
        except CaptureError:
            # Adapter closes session and keeps a fixed diagnostic; no raw flow logging.
            pass

    def error(self, flow):
        if MARK in flow.metadata:
            try:
                self.adapter.transport_error(flow.metadata.pop(MARK))
            except CaptureError:
                pass
