"""One isolated, bounded browser visit; never solves challenges or uses user cookies."""

import asyncio
import hashlib
import os
from datetime import UTC, datetime

from xhs_platform.contracts.core import Error
from xhs_platform.monitoring.fetchers.http import MAX_BODY_BYTES, target_url, url_matches
from xhs_platform.monitoring.models import FetchMetadata, FetchResponse
from xhs_platform.monitoring.parsers.common import html_risk_code

FALLBACK_CODES = {
    "MONITOR_FETCH_TIMEOUT",
    "MONITOR_FETCH_FAILED",
    "MONITOR_PARSE_CHANGED",
    "MONITOR_SSR_STATE_MISSING",
    "MONITOR_SSR_JSON_CHANGED",
    "MONITOR_SHOP_FIELDS_INCOMPLETE",
}


async def fetch_browser(kind, target, *, channel=None, timeout=25):
    meta = FetchMetadata(request_url=str(target_url(kind, target)), started_at=datetime.now(UTC))
    body, error = b"", None
    try:
        from playwright.async_api import async_playwright

        async with asyncio.timeout(timeout), async_playwright() as playwright:
            # Headed Chromium (under Xvfb) is required: headless mode exposes a
            # `HeadlessChrome` UA/brand that the platform flags as automation.
            browser = await playwright.chromium.launch(channel=channel, headless=False)
            try:
                context = await browser.new_context()
                # Hide the automation marker that Playwright exposes by default.
                await context.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                page = await context.new_page()
                count = 0
                captured = []

                async def route(r):
                    nonlocal count
                    count += 1
                    if count > 60 or r.request.resource_type in ("image", "font", "media"):
                        await r.abort()
                    else:
                        await r.continue_()

                await context.route("**/*", route)

                async def receive(response):
                    if url_matches(kind, target, response.url):
                        content_length = response.headers.get("content-length")
                        if content_length and int(content_length) > MAX_BODY_BYTES:
                            return
                        captured.append((response.status, await response.body()))

                page.on("response", receive)
                url = (
                    f"https://www.xiaohongshu.com/goods-detail/{target}"
                    if kind == "goods"
                    else str(target_url(kind, target))
                )
                response = await page.goto(url, wait_until="domcontentloaded", timeout=20000)
                status = response.status if response else None
                # Check the normal page before waiting for structured product data.
                html = (await page.content()).encode()
                risk = html_risk_code(html)
                if status in (401, 403, 429, 461, 471) or risk or "/login" in page.url:
                    error = Error(
                        code=risk or "RATE_LIMITED" if status == 429 else risk or "AUTH_REQUIRED",
                        category="risk",
                        message="浏览器访问需要人工处理",
                    )
                else:
                    if kind == "goods":
                        for _ in range(30):
                            if captured:
                                break
                            await asyncio.sleep(0.1)
                    if kind == "shop":
                        body = html
                    elif captured:
                        status, body = captured[0]
                    if len(body) > MAX_BODY_BYTES:
                        body = b""
                    meta.http_status = status
                    meta.final_url = str(target_url(kind, target))
            finally:
                await browser.close()
    except ImportError:
        error = Error(
            code="BROWSER_NOT_INSTALLED", category="technical", message="浏览器备用组件尚未安装"
        )
    except Exception:  # noqa: BLE001 -- isolate optional browser/runtime failures
        error = Error(
            code="BROWSER_READ_FAILED", category="technical", message="浏览器备用读取未完成"
        )
    meta.finished_at = datetime.now(UTC)
    meta.response_sha256 = hashlib.sha256(body).hexdigest()
    return FetchResponse(kind, target, body, meta, error)


async def fallback(gate, response, result, parse):
    if (
        os.environ.get("XHS_MONITOR_BROWSER_FALLBACK", "false").lower() != "true"
        or result.status != "failed"
        or result.error.code not in FALLBACK_CODES
    ):
        return response, result
    backup = await gate.call(fetch_browser, response.target_type, response.target_id)
    parsed = parse(backup)
    if parsed.payload:
        parsed.extract_source = "browser_dom"
    return backup, parsed


async def anonymous_session_state(context, page, *, ready_timeout=5, required_cookies=()):
    """Export this context's cookies and actual browser headers after bounded readiness."""
    from xhs_platform.monitoring.fetchers.http import browser_headers
    from xhs_platform.monitoring.identities import IdentityUnavailable

    async with asyncio.timeout(ready_timeout):
        while True:
            cookies = await context.cookies()
            cookies = [c for c in cookies if c['domain'].lstrip('.') in {'xiaohongshu.com','www.xiaohongshu.com','mall.xiaohongshu.com'}]
            # DOMContentLoaded can precede the page's anonymous session setup.
            # Exporting its first cookie closes the browser before that setup finishes.
            if cookies and set(required_cookies) <= {c['name'] for c in cookies}:
                break
            await asyncio.sleep(.1)
    info = await page.evaluate('''() => ({ua:navigator.userAgent, platform:navigator.userAgentData?.platform,
        brands:navigator.userAgentData?.brands})''')
    platform = info.get('platform') or ('Linux' if 'Linux' in info['ua'] else 'Windows' if 'Windows' in info['ua'] else 'macOS')
    headers = browser_headers(platform, info['ua'])
    if info.get('brands'):
        headers['sec-ch-ua'] = ', '.join('"' + b['brand'] + '";v="' + b['version'] + '"' for b in info['brands'])
    else:
        import re
        version = re.search(r'(?:Chrome|Chromium)/(\d+)', info['ua'])
        if not version:
            raise IdentityUnavailable('MONITOR_SESSION_BROWSER_UNKNOWN')
        headers['sec-ch-ua'] = '"Chromium";v="' + version[1] + '"'
    return {'headers': headers, 'cookies': cookies}
