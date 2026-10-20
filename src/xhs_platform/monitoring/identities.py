"""Bounded anonymous browser sessions; credentials never appear in public status."""

import asyncio
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from http.cookiejar import Cookie
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from xhs_platform.monitoring.parsers.common import html_risk_code


class IdentityUnavailable(Exception):
    def __init__(self, code="MONITOR_IDENTITY_UNAVAILABLE"):
        self.code = code
        super().__init__(code)


@dataclass
class Identity:
    id: str
    headers: dict
    cookies: list
    created_at: float
    status: str = "active"
    generation: str = field(default_factory=lambda: uuid4().hex)
    proxy: str | None = None

    def usable(self, now, refresh_seconds):
        return (
            self.status == "active"
            and now < self.created_at + refresh_seconds
            and not any(0 < c.get("expires", -1) <= now for c in self.cookies)
        )

    async def inject(self, request):
        request.headers.pop("authorization", None)
        request.headers.pop("cookie", None)
        if request.url.scheme != "https" or request.url.host not in {
            "mall.xiaohongshu.com",
            "www.xiaohongshu.com",
        }:
            return
        request.headers.update(self.headers)
        jar = httpx.Cookies()
        for c in self.cookies:
            domain = c["domain"]
            if domain.lstrip(".") not in {
                "xiaohongshu.com",
                "www.xiaohongshu.com",
                "mall.xiaohongshu.com",
            }:
                continue
            expires = c.get("expires", -1)
            jar.jar.set_cookie(
                Cookie(
                    0,
                    c["name"],
                    c["value"],
                    None,
                    False,
                    domain,
                    domain.startswith("."),
                    domain.startswith("."),
                    c.get("path", "/"),
                    True,
                    c.get("secure", True),
                    int(expires) if expires > 0 else None,
                    expires <= 0,
                    None,
                    None,
                    {},
                    False,
                )
            )
        jar.set_cookie_header(request)


async def produce_identity(kind, target, *, proxy=None, init_proxy=None, timeout=30, channel=None):
    """Normal anonymous navigation only. A challenge is never solved or retried here.

    ``proxy`` is the exit IP the resulting identity is *bound to* (used later for
    high-frequency HTTP consumption). ``init_proxy`` is the exit IP the browser
    uses to *produce* the anonymous session. They are split so identity
    production can run over a fast, stable direct link while consumption stays
    on a rotating proxy pool: residential proxies often fail browser navigation
    (slow / 407 / tunnel-auth), which would otherwise stall the whole pool.
    """
    from playwright.async_api import async_playwright

    from xhs_platform.monitoring.fetchers.browser import anonymous_session_state

    stage = "launch"
    missing_cookies = []
    try:
        async with asyncio.timeout(timeout), async_playwright() as playwright:
            # Headed Chromium (under Xvfb) is required: headless mode exposes a
            # `HeadlessChrome` UA/brand that the platform flags as automation.
            launch = {"headless": False}
            if init_proxy:
                parsed = urlsplit(init_proxy)
                launch["proxy"] = {"server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"}
                if parsed.username:
                    launch["proxy"].update(username=parsed.username, password=parsed.password or "")
            if channel:
                launch["channel"] = channel
            browser = await playwright.chromium.launch(**launch)
            try:
                context = await browser.new_context(locale="zh-CN", timezone_id="Asia/Shanghai")
                # Hide the automation marker that Playwright exposes by default.
                await context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                page = await context.new_page()
                # The standalone shop page may only issue acw_tc, not the web
                # app's full anonymous session. Initialize shared credentials on
                # the normal web entry; the actual shop fetch still uses its ID.
                url = (
                    f"https://www.xiaohongshu.com/goods-detail/{target}"
                    if kind == "goods"
                    else "https://www.xiaohongshu.com/explore"
                )
                stage = "navigation"
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=int(timeout * 800)
                )
                if (
                    (response and response.status in (401, 403, 429, 461, 471))
                    or "/login" in page.url
                    or html_risk_code((await page.content()).encode())
                ):
                    raise IdentityUnavailable("MONITOR_SESSION_RESTRICTED")
                stage = "session_export"
                required = {"a1", "webId", "websectiga"}
                try:
                    state = await anonymous_session_state(
                        context, page, required_cookies=required
                    )
                except TimeoutError:
                    # A late challenge/login must not become an ordinary retry.
                    if "/login" in page.url or html_risk_code((await page.content()).encode()):
                        raise IdentityUnavailable("MONITOR_SESSION_RESTRICTED") from None
                    missing_cookies = sorted(required - {c["name"] for c in await context.cookies()})
                    raise
                # Session initialization may navigate after DOMContentLoaded.
                if "/login" in page.url or html_risk_code((await page.content()).encode()):
                    raise IdentityUnavailable("MONITOR_SESSION_RESTRICTED")
                return Identity(uuid4().hex, state["headers"], state["cookies"], time.time(), proxy=proxy)
            finally:
                unwinding = sys.exc_info()[0] is not None
                try:
                    await browser.close()
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "monitor_session_close_failed exception=%s", type(exc).__name__
                    )
                    if not unwinding:
                        raise
    except IdentityUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 -- isolate the optional browser runtime
        logging.getLogger(__name__).warning(
            "monitor_session_refresh_failed stage=%s exception=%s missing_cookie_names=%s",
            stage, type(exc).__name__, missing_cookies,
        )
        raise IdentityUnavailable("MONITOR_SESSION_REFRESH_FAILED") from None


class IdentityPool:
    def __init__(
        self,
        path,
        *,
        size=2,
        refresh_seconds=3600,
        producer=produce_identity,
        proxy=None,
        proxies=None,
        timeout=30,
        channel=None,
        proxy_cooldown_seconds=1800,
        proxy_block_threshold=2,
        init_via_proxy=False,
    ):
        if not 1 <= size <= 64 or refresh_seconds < 1:
            raise ValueError("Finite identity pool required")
        self.path = Path(path)
        self.size, self.refresh_seconds = size, refresh_seconds
        self.producer, self.timeout, self.channel = producer, timeout, channel
        # When True, identity production (browser navigation) also runs through
        # the proxy. Default False: production runs direct, consumption via proxy.
        self.init_via_proxy = init_via_proxy
        self.lock = asyncio.Lock()
        self.identities = []
        self.clients = {}
        self.image_client = None
        self.cursor = 0
        self.refreshes = 0
        # Resolve the proxy pool: explicit list > legacy single proxy > direct.
        if proxies:
            self.proxies = list(dict.fromkeys(p for p in proxies if p))
        elif proxy:
            self.proxies = [proxy]
        else:
            self.proxies = []
        self.proxy = self.proxies[0] if self.proxies else None
        self.proxy_cooldown_seconds = proxy_cooldown_seconds
        # How many consecutive blocked identities on one proxy before we decide
        # that exit IP is itself flagged and cool it down (layered fallback:
        # rotate identity first, rotate IP only after the threshold is hit).
        self.proxy_block_threshold = max(1, proxy_block_threshold)
        # proxy -> monotonic timestamp when its cooldown expires (0 = usable now).
        self.cooldown_until: dict[str, float] = {}
        # proxy -> consecutive blocked identity count since the last reset.
        self.blocked_per_proxy: dict[str, int] = {}
        self._proxy_cursor = 0
        if self.path.exists():
            self.identities = [
                Identity(**r) for r in json.loads(self.path.read_text())["identities"]
            ][:size]
            self.path.chmod(0o600)

    def _proxy_available(self, proxy, now=None):
        """A proxy is usable when it is not inside its cooldown window."""
        if proxy is None:
            return True
        return time.monotonic() >= self.cooldown_until.get(proxy, 0.0)

    def _pick_proxy(self):
        """Round-robin over proxies that are currently out of cooldown.

        Falls back to any proxy (even a cooling one) only when every proxy is
        cooling, so a lone proxy can still self-heal once its window lapses.
        """
        if not self.proxies:
            return None
        now = time.monotonic()
        available = [p for p in self.proxies if self._proxy_available(p)]
        if not available:
            # All cooling: return the one whose cooldown ends soonest.
            return min(self.proxies, key=lambda p: self.cooldown_until.get(p, 0.0))
        self._proxy_cursor = (self._proxy_cursor + 1) % len(available)
        return available[self._proxy_cursor]

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        try:
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as out:
                json.dump({"identities": [asdict(i) for i in self.identities]}, out)
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)

    async def acquire(self, kind, target):
        async with self.lock:
            active = [i for i in self.identities if i.usable(time.time(), self.refresh_seconds)]
            if active:
                identity = active[self.cursor % len(active)]
                self.cursor += 1
                return identity
            # All pooled identities are blocked/expired. Instead of parking forever
            # (MONITOR_SESSION_RESTRICTED), self-heal: drop the stale pool and produce
            # a fresh identity on a proxy that is currently out of cooldown. This lets a
            # rotating proxy pool keep crawling at high frequency without operator input.
            if self.identities and all(i.status == "blocked" for i in self.identities):
                self.identities = []
                self.cursor = 0
            proxy = self._pick_proxy()
            init_proxy = proxy if self.init_via_proxy else None
            identity = await self.producer(
                kind, target, proxy=proxy, init_proxy=init_proxy,
                timeout=self.timeout, channel=self.channel,
            )
            if not identity.cookies:
                raise IdentityUnavailable("MONITOR_SESSION_EMPTY")
            self.identities = [
                i for i in self.identities if i.usable(time.time(), self.refresh_seconds)
            ]
            self.identities.append(identity)
            self.refreshes += 1
            self.save()
            return identity

    async def prepare(self, kind, target):
        """Fill the configured pool once; failed acquisition is bounded, not a retry loop."""
        await self.acquire(kind, target)
        async with self.lock:
            while len(self.identities) < self.size:
                proxy = self._pick_proxy()
                init_proxy = proxy if self.init_via_proxy else None
                identity = await self.producer(
                    kind, target, proxy=proxy, init_proxy=init_proxy,
                    timeout=self.timeout, channel=self.channel,
                )
                if not identity.cookies:
                    raise IdentityUnavailable("MONITOR_SESSION_EMPTY")
                self.identities.append(identity)
                self.refreshes += 1
                self.save()

    def block(self, identity_id):
        """Mark one identity blocked and immediately cool its exit IP.

        A pool entry is created one-per-proxy, so a single block already means
        "this exit IP just tripped the behavioral block". Cooling that proxy at
        once lets ``_pick_proxy`` move to a different, healthy IP on the next
        acquire instead of round-robin landing back on the flagged one. The
        ``proxy_block_threshold`` only upgrades a proxy to a longer ban after
        repeated trips.
        """
        for identity in self.identities:
            if identity.id == identity_id:
                identity.status = "blocked"
                proxy = identity.proxy
                if proxy:
                    # Short cooldown so the pool rotates away from this IP now.
                    short_cool = min(
                        self.proxy_cooldown_seconds,
                        max(30, self.proxy_cooldown_seconds // 8),
                    )
                    self.cooldown_until[proxy] = time.monotonic() + short_cool
                    count = self.blocked_per_proxy.get(proxy, 0) + 1
                    self.blocked_per_proxy[proxy] = count
                    if count >= self.proxy_block_threshold:
                        # Repeated trips: lengthen to the full cooldown window.
                        self.cooldown_until[proxy] = (
                            time.monotonic() + self.proxy_cooldown_seconds
                        )
                        self.blocked_per_proxy[proxy] = 0
        self.save()

    def summary(self):
        return {
            "identities": len(self.identities),
            "active": sum(i.usable(time.time(), self.refresh_seconds) for i in self.identities),
            "blocked": sum(i.status == "blocked" for i in self.identities),
            "refreshes": self.refreshes,
            "proxies": len(self.proxies),
            "proxies_cooling": sum(
                1 for p in self.proxies if not self._proxy_available(p)
            ),
        }

    async def send(self, request, **kwargs):
        kind = "goods" if request.url.host == "mall.xiaohongshu.com" else "shop"
        target = (
            request.url.params.get("item_id")
            if kind == "goods"
            else request.url.path.rsplit("/", 1)[-1]
        )
        await self.prepare(kind, target)
        identity = await self.acquire(kind, target)
        if identity.id not in self.clients:
            # Each identity binds to the exit IP it was created on, so the request
            # fingerprint (Cookie + client-hints) stays consistent with its proxy.
            self.clients[identity.id] = httpx.AsyncClient(
                proxy=identity.proxy or self.proxy,
                trust_env=False,
                timeout=self.timeout,
                event_hooks={"request": [identity.inject]},
            )
        request.extensions["monitor_identity"] = identity.id
        return await self.clients[identity.id].send(request, **kwargs)

    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        # Image traffic uses a separate anonymous client with no session jar.
        if self.image_client is None:
            self.image_client = httpx.AsyncClient(
                proxy=self.proxy, trust_env=False, timeout=self.timeout
            )
        async with self.image_client.stream(method, url, **kwargs) as response:
            yield response

    async def close_retired_clients(self):
        """Call between shards, after all owned network work has drained."""
        retained = {identity.id for identity in self.identities}
        retired = [key for key in self.clients if key not in retained]
        for key in retired:
            await self.clients.pop(key).aclose()

    async def aclose(self):
        await asyncio.gather(*(client.aclose() for client in self.clients.values()))
        self.clients.clear()
        if self.image_client is not None:
            await self.image_client.aclose()
            self.image_client = None
