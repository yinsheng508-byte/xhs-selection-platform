"""Bounded serial hook execution, independent of the proxy event loop."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor


class HookProcessor:
    def __init__(self, hook, fail, *, max_pending=16, max_bytes=8 * 1024 * 1024,
                 timeout=15, monotonic=time.monotonic):
        self.hook, self.fail = hook, fail
        self.max_pending, self.max_bytes, self.timeout = max_pending, max_bytes, timeout
        self.clock = monotonic
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture-response")
        self.pending = self.byte_count = 0
        self.started = None
        self.closed = False
        self.failed = False

    def _fail(self, reason):
        self.failed = True
        self.fail(reason)

    def healthy(self):
        return not self.closed and not self.failed and (self.started is None or self.clock() - self.started < self.timeout)

    async def _run(self, method, flow):
        if self.closed or self.failed:
            return
        if hasattr(self.hook,"accepts") and not self.hook.accepts(method,flow):
            return
        response = getattr(flow, "response", None)
        size = len(getattr(response, "raw_content", None) or b"") if method == "response" else 0
        if self.pending >= self.max_pending or self.byte_count + size > self.max_bytes:
            self._fail("CAPTURE_PROCESSING_BACKPRESSURE")
            return
        self.pending += 1
        self.byte_count += size
        def work():
            self.started = self.clock()
            try:
                if not self.closed and not self.failed:
                    getattr(self.hook, method)(flow)
            finally:
                self.started = None
        try:
            await asyncio.wait_for(asyncio.wrap_future(self.pool.submit(work)), self.timeout)
        except TimeoutError:
            self._fail("CAPTURE_PROCESSING_TIMEOUT")
        except Exception:  # noqa: BLE001 -- fixed sidecar boundary, no remote content
            self._fail("CAPTURE_PROCESSING_FAILED")
        finally:
            self.pending -= 1
            self.byte_count -= size

    async def request(self, flow):
        await self._run("request", flow)

    async def response(self, flow):
        await self._run("response", flow)

    async def error(self, flow):
        await self._run("error", flow)

    def close(self):
        self.closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
