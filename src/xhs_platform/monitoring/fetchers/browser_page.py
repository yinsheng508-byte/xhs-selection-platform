"""Normal homepage session and bounded page fetches; no signature or identity rotation."""

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from time import monotonic
from urllib.parse import urlsplit

import httpx

from xhs_platform.contracts.core import Error
from xhs_platform.monitoring.fetchers.browser import anonymous_session_state
from xhs_platform.monitoring.fetchers.http import MAX_BODY_BYTES, retry_after_seconds, target_url
from xhs_platform.monitoring.models import FetchMetadata, FetchResponse
from xhs_platform.monitoring.parsers.common import html_risk_code

FETCH = """async ({url,timeout,limit}) => {
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),timeout);
  try {
    const r=await fetch(url,{credentials:'include',signal:controller.signal,redirect:'error'});
    const reader=r.body.getReader(); const chunks=[]; let size=0;
    while(true) {
      const {done,value}=await reader.read(); if(done) break;
      size+=value.length;
      if(size>limit) {await reader.cancel(); return {error:'MONITOR_RESPONSE_TOO_LARGE'};}
      chunks.push(value);
    }
    const bytes=new Uint8Array(size); let offset=0;
    for(const c of chunks) {bytes.set(c,offset);offset+=c.length;}
    let binary='';
    for(let i=0;i<size;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
    return {status:r.status,url:r.url,body:btoa(binary),
      content_type:r.headers.get('content-type'),retry_after:r.headers.get('retry-after')};
  } catch(e) {return {error:e.name==='AbortError'?'MONITOR_FETCH_TIMEOUT':'MONITOR_FETCH_FAILED'};}
  finally {clearTimeout(timer);}
}"""


class BrowserPageTransport:
    def __init__(
        self,
        *,
        pages=1,
        timeout=30,
        channel=None,
        headless=False,
        access_state=None,
        session_seconds=1800,
    ):
        if not 1 <= pages <= 4 or timeout <= 0:
            raise ValueError("Between 1 and 4 bounded browser pages required")
        self.size, self.timeout, self.channel = pages, timeout, channel
        self.headless, self.access_state = headless, access_state
        self.session_seconds = session_seconds
        self.lock = asyncio.Lock()
        self.available = asyncio.Queue()
        self.playwright = self.browser = self.context = None
        self.started = 0
        self.page_phases = {}
        self.halted = False
        self.technical_failures = 0
        self.on_risk = None
        self.last_risk_http_status = None
        self.close_timeout = 3
        # 461 is a cold-start soft block (a headed browser's first 1-3 hits
        # return 461, then the risk control releases it) AND a session-aging
        # signal (a long-lived session keeps returning 461). Distinguish them:
        #  - cold start: retry IN PLACE on the same session until it releases;
        #  - aging:     only after many in-place 461s, rebuild a fresh session.
        self.access_blocked_streak = 0
        self.access_block_threshold = 3
        # In-place retries per session to cross the cold-start soft block.
        self.cold_start_retries = 5
        # How many fresh sessions to try before reporting a hard risk.
        self.session_rebuilds = 1
        self.before_retry = None
        self.on_request = None
        self.on_response = None
        # Assets use their own ordinary anonymous HTTP transport, never page cookies.
        self.images = httpx.AsyncClient(trust_env=False, timeout=timeout)

    def _risk(self, code, *, http_status=None):
        self.halted = True
        self.last_risk_http_status = http_status
        if self.on_risk:
            self.on_risk(code)

    async def _start(self):
        async with self.lock:
            if self.context is not None:
                return
            if self.halted or self.access_state and self.access_state.outcome():
                raise RuntimeError("MONITOR_ACCESS_PAUSED")
            from playwright.async_api import async_playwright

            try:
                async with asyncio.timeout(self.timeout):
                    self.playwright = await async_playwright().start()
                    self.browser = await self.playwright.chromium.launch(
                        headless=self.headless, channel=self.channel
                    )
                    self.context = await self.browser.new_context(
                        locale="zh-CN", timezone_id="Asia/Shanghai"
                    )
                    for _ in range(self.size):
                        page = await self.context.new_page()
                        phase = {"ready": False, "requests": 0, "role": "home"}
                        self.page_phases[page] = phase

                        async def route(request_route, _request, phase=phase, page=page):
                            phase["requests"] += 1
                            url = urlsplit(request_route.request.url)
                            data_request = (
                                url.hostname == "mall.xiaohongshu.com"
                                and url.path.startswith("/api/store/")
                            ) or (
                                url.hostname == "www.xiaohongshu.com"
                                and url.path.startswith("/shop/")
                            )
                            if phase.get("navigation") and (not _request.is_navigation_request() or _request.frame != page.main_frame):
                                await request_route.abort()
                                return
                            if phase.get("navigation") and url.hostname == "www.xiaohongshu.com":
                                if url.path.startswith(("/captcha", "/web-login", "/login")):
                                    self._risk("AUTH_REQUIRED" if "login" in url.path else "SECURITY_CHALLENGE")
                            if phase.get("navigation") and request_route.request.url != phase["navigation_url"]:
                                await request_route.abort()
                                return
                            # Match the verified finite C route: bound homepage
                            # initialization, then stop incidental background traffic.
                            if self.halted or (
                                phase["ready"] and not data_request
                            ) or (not phase["ready"] and phase["requests"] > 150):
                                await request_route.abort()
                            else:
                                await request_route.fallback()

                        await page.route("**/*", route)
                        page.on("response", self._response)
                        await self._prepare_home(page)
                        self.available.put_nowait(page)
                    self.started = monotonic()
            except BaseException:
                await self._close_browser()
                raise

    async def _prepare_home(self, page):
        phase = self.page_phases[page]
        phase.update(ready=False, requests=0, navigation=False)
        response = await page.goto(
            "https://www.xiaohongshu.com/", wait_until="domcontentloaded"
        )
        risk = html_risk_code((await page.content()).encode())
        if (
            self.halted
            or risk
            or "/captcha" in page.url
            or "/web-login" in page.url
            or (response and response.status in (401, 403, 429, 461, 471))
        ):
            self._risk(risk or "MONITOR_SESSION_RESTRICTED")
            raise RuntimeError("MONITOR_SESSION_RESTRICTED")
        await anonymous_session_state(
            self.context,
            page,
            ready_timeout=8,
            required_cookies={"a1", "webId", "websectiga"},
        )
        phase["ready"] = True
        phase["role"] = "home"

    def _response(self, response):
        # Notify the common dispatcher as soon as headers arrive, before DB work.
        url = urlsplit(response.url)
        is_data = (
            url.hostname == "mall.xiaohongshu.com" and url.path.startswith("/api/store/")
        ) or (url.hostname == "www.xiaohongshu.com" and url.path.startswith("/shop/"))
        if not is_data:
            return
        if response.status not in (401, 403, 429, 461, 471):
            if 200 <= response.status < 300:
                self.access_blocked_streak = 0
            return
        code = (
            "AUTH_REQUIRED"
            if response.status == 401
            else "RATE_LIMITED"
            if response.status == 429
            else "MONITOR_ACCESS_BLOCKED"
        )
        # Count across browser lifetimes. Only a genuine successful response
        # resets this streak; rebuilding a context is not recovery evidence.
        # The threshold is deliberately far above the in-place cold-start retry
        # budget (cold_start_retries) so a single target's cold start never
        # trips the global halt — only a sustained cross-target 461 storm does.
        if response.status == 461:
            self.access_blocked_streak += 1
            if self.access_blocked_streak >= self.access_block_threshold:
                self._risk(code, http_status=461)
            return
        # Non-461 risk statuses (401/403/429/471) remain immediate: they are
        # persistent auth/rate signals, not a transient cold-start artifact.
        self.access_blocked_streak = 0
        self._risk(code, http_status=response.status)

    async def fetch_target(self, kind, target, **_budgets):
        url = str(target_url(kind, target))
        meta = FetchMetadata(request_url=url, started_at=datetime.now(UTC))
        tick, body, error = monotonic(), b"", None
        page = None
        retry_error = None
        try:
            if self.halted or self.access_state and self.access_state.outcome():
                error = Error(code="MONITOR_SESSION_RESTRICTED", category="risk",
                              message="访问已暂停", retryable=False)
            else:
                async with asyncio.timeout(self.timeout):
                    await self._start()
                    page = await self.available.get()
                # One bounded chain. A cold recovery later retires the browser;
                # rebuilding here must never multiply requests or overwrite success.
                for attempt_index in range(min(5, self.access_block_threshold)):
                    if self.halted or self.access_state and self.access_state.outcome():
                        raise RuntimeError("MONITOR_SESSION_RESTRICTED")
                    if attempt_index:
                        try:
                            if self.before_retry is None:
                                raise RuntimeError("MONITOR_RETRY_GATE_MISSING")
                            await self.before_retry()
                        except Exception as exc:
                            retry_error = exc
                            error = None
                            break
                    if self.on_request:
                        self.on_request()
                    async with asyncio.timeout(self.timeout):
                        phase = self.page_phases.get(page)
                        if kind == "shop":
                            if phase is not None:
                                phase.update(navigation=True, role="shop", navigation_url=url)
                            result = await self._read_shop_document(page, url)
                        else:
                            if phase is not None and phase["role"] != "home":
                                await self._prepare_home(page)
                            result = await page.evaluate(
                                FETCH,
                                {"url": url, "timeout": int(self.timeout * 1000),
                                 "limit": MAX_BODY_BYTES},
                            )
                    if result.get("error"):
                        code = result["error"]
                        self.technical_failures += 1
                        if self.technical_failures >= 2:
                            self._risk("MONITOR_SESSION_REFRESH_FAILED")
                            code = "MONITOR_SESSION_REFRESH_FAILED"
                        error = Error(code=code, category="technical", message=code, retryable=True)
                        break
                    body = result["raw_body"] if "raw_body" in result else base64.b64decode(result["body"], validate=True)
                    if len(body) > MAX_BODY_BYTES:
                        raise ValueError("Response size exceeded")
                    meta.http_status, meta.final_url = result["status"], result["url"]
                    if self.on_response:
                        self.on_response(meta.http_status)
                    meta.content_type = result.get("content_type")
                    meta.retry_after_seconds = retry_after_seconds(result.get("retry_after"))
                    meta.response_sha256 = hashlib.sha256(body).hexdigest()
                    self.technical_failures = 0
                    risk = html_risk_code(body)
                    if risk:
                        # A challenge/login page remains a hard stop even if
                        # its HTTP envelope happens to be 461.
                        self._risk(risk)
                        error = Error(code=risk, category="risk", message=risk, retryable=False)
                        break
                    if meta.http_status != 461 or error is not None:
                        break
                    if attempt_index + 1 == min(5, self.access_block_threshold):
                        if not self.halted:
                            self._risk("MONITOR_ACCESS_BLOCKED", http_status=461)
                        error = Error(code="MONITOR_ACCESS_BLOCKED", category="risk",
                                      message="有限同会话重试后访问仍受限", retryable=False)
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            restricted = self.halted
            if not restricted:
                self.technical_failures += 1
            code = ("MONITOR_SESSION_RESTRICTED" if restricted else
                    "MONITOR_FETCH_TIMEOUT" if isinstance(exc, TimeoutError) else
                    "MONITOR_FETCH_FAILED")
            if not restricted and self.technical_failures >= 2:
                code = "MONITOR_SESSION_REFRESH_FAILED"
                self._risk(code)
            error = Error(code=code, category="risk" if restricted else "technical",
                          message=code, retryable=not restricted)
        finally:
            if page is not None and self.context is not None:
                self.available.put_nowait(page)
            # All terminal paths retain the actual response and sampling time,
            # including exhausted restrictions and cancellation/drain paths.
            meta.finished_at = datetime.now(UTC)
            meta.elapsed_ms = round((monotonic() - tick) * 1000)
        if retry_error is not None:
            raise retry_error
        return FetchResponse(kind, target, body, meta, error)

    async def _read_shop_document(self, page, url):
        # Count decoded network bytes, including gzip expansion, before asking
        # Playwright to copy the complete response into the Python process.
        session = await self.context.new_cdp_session(page)
        complete = asyncio.Event()
        request_id, received, oversized, stop = None, 0, False, None

        def requested(event):
            nonlocal request_id
            if event.get("type") == "Document" and event["request"]["url"] == url:
                request_id = event["requestId"]

        def chunk(event):
            nonlocal received, oversized, stop
            if event["requestId"] != request_id:
                return
            received += event["dataLength"]
            if received > MAX_BODY_BYTES and not oversized:
                oversized = True
                stop = asyncio.create_task(session.send("Page.stopLoading"))
                complete.set()

        def finished(event):
            if event["requestId"] == request_id:
                complete.set()

        session.on("Network.requestWillBeSent", requested)
        session.on("Network.dataReceived", chunk)
        session.on("Network.loadingFinished", finished)
        session.on("Network.loadingFailed", finished)
        try:
            await session.send("Network.enable", {
                "maxTotalBufferSize": MAX_BODY_BYTES * 2,
                "maxResourceBufferSize": MAX_BODY_BYTES,
            })
            response = await page.goto(url, wait_until="commit")
            if response is None:
                raise RuntimeError("Missing navigation response")
            length = response.headers.get("content-length")
            if length and int(length) > MAX_BODY_BYTES:
                await session.send("Page.stopLoading")
                return {"error": "MONITOR_RESPONSE_TOO_LARGE"}
            await complete.wait()
            if oversized:
                return {"error": "MONITOR_RESPONSE_TOO_LARGE"}
            body = await response.body()
            if len(body) > MAX_BODY_BYTES:
                return {"error": "MONITOR_RESPONSE_TOO_LARGE"}
            return {"status": response.status, "url": response.url,
                    "raw_body": body, "content_type": response.headers.get("content-type"),
                    "retry_after": response.headers.get("retry-after")}
        except Exception:
            if oversized:
                return {"error": "MONITOR_RESPONSE_TOO_LARGE"}
            raise
        finally:
            for operation in (stop, session.detach()):
                if operation is not None:
                    try:
                        async with asyncio.timeout(self.close_timeout):
                            await operation
                    except Exception:
                        self._risk("MONITOR_BROWSER_CLOSE_FAILED")

    def stream(self, *args, **kwargs):
        return self.images.stream(*args, **kwargs)

    async def _close_browser(self):
        for obj in (self.context, self.browser):
            if obj is not None:
                try:
                    async with asyncio.timeout(self.close_timeout):
                        await obj.close()
                except Exception:
                    self._risk("MONITOR_BROWSER_CLOSE_FAILED")
        if self.playwright is not None:
            try:
                async with asyncio.timeout(self.close_timeout):
                    await self.playwright.stop()
            except Exception:
                self._risk("MONITOR_BROWSER_CLOSE_FAILED")
        self.context = self.browser = self.playwright = None
        self.available = asyncio.Queue()
        self.page_phases.clear()
        # A fresh session starts a clean streak: the 461 signal is per-session,
        # so an aged session's streak must not carry over into a new one.
        self.access_blocked_streak = 0

    async def close_retired_clients(self):
        # Worker calls only after the shard has drained, never during a fetch.
        if self.halted:
            # Close after the shard drains, including while its cooldown runs.
            # Restart only after the shared cooldown expires and no hold exists.
            await self._close_browser()
            if self.access_state and not self.access_state.outcome():
                self.halted = False
                self.access_blocked_streak = 0
                self.last_risk_http_status = None
        if self.context is not None and monotonic() - self.started >= self.session_seconds:
            await self._close_browser()

    async def aclose(self):
        await self._close_browser()
        await self.images.aclose()

    def summary(self):
        return {
            "transport": "browser_page",
            "shop_read_mode": "normal_navigation",
            "pages": self.size,
            "ready": self.context is not None,
            "halted": self.halted,
        }
