import asyncio
import hashlib
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from urllib.parse import quote

import httpx
from pydantic import TypeAdapter, ValidationError

from xhs_platform.contracts.core import Error, Identity
from xhs_platform.monitoring.models import FetchMetadata, FetchResponse

GOODS_ENDPOINT = "https://mall.xiaohongshu.com/api/store/jpd/edith/detail/h5/toc"
SHOP_ENDPOINT = "https://www.xiaohongshu.com/shop/"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
# A realistic browser fingerprint header set. The mall detail endpoint's 461
# behavioral block keys on BOTH a complete session cookie AND these
# client-hint headers; a bare UA+Referer request is blocked even with a valid
# cookie. Missing sec-ch-ua / accept / accept-language => 461.
BROWSER_HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.xiaohongshu.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "sec-ch-ua": '"Chromium";v="130", "Google Chrome";v="130", "Not.A/Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
}
def browser_headers(platform="macOS", user_agent=None):
    platform_ua = {
        "macOS": "Macintosh; Intel Mac OS X 10_15_7",
        "Linux": "X11; Linux x86_64",
        "Windows": "Windows NT 10.0; Win64; x64",
    }
    if platform not in platform_ua:
        raise ValueError("Unsupported browser platform")
    headers = dict(BROWSER_HEADERS)
    headers["User-Agent"] = user_agent or UA.replace(
        "Macintosh; Intel Mac OS X 10_15_7", platform_ua[platform]
    )
    headers["sec-ch-ua-platform"] = '"' + platform + '"'
    return headers


MAX_BODY_BYTES = 4 * 1024 * 1024


def retry_after_seconds(value, *, now=None):
    if not value:
        return None
    try:
        seconds = int(value) if value.isdigit() else int((parsedate_to_datetime(value) - (now or datetime.now(UTC))).total_seconds())
        return min(86400, max(0, seconds))
    except (TypeError, ValueError, OverflowError):
        return None


def target_identity(value):
    value = TypeAdapter(Identity).validate_python(value)
    if "://" in value or any(ord(char) < 32 for char in value):
        raise ValueError("Use a platform ID, not a URL or control characters")
    return value


def target_url(kind, target):
    if kind == "goods":
        return httpx.URL(GOODS_ENDPOINT, params={"version": "0.0.5", "item_id": target})
    return httpx.URL(SHOP_ENDPOINT + quote(target, safe=""))


def url_matches(kind, target, url):
    try:
        parsed = httpx.URL(url)
        canonical = target_url(kind, target)
        return (
            parsed.scheme == "https"
            and parsed.host == canonical.host
            and parsed.port in (None, 443)
            and not parsed.userinfo
            and parsed.path == canonical.path
            and parsed.params == canonical.params
        )
    except (ValueError, httpx.InvalidURL):
        return False


async def fetch_target(
    client, kind, identity, *, max_body_bytes=MAX_BODY_BYTES, total_timeout=30.0, max_redirects=3, headers=None
):
    """One request with bounded safe redirects. No retries or client.close()."""
    try:
        target = target_identity(identity)
    except (ValidationError, ValueError):
        return FetchResponse(
            kind,
            None,
            b"",
            FetchMetadata(),
            Error(
                code="MONITOR_INVALID_INPUT",
                category="validation",
                message="A platform identity is required",
            ),
        )
    if max_body_bytes < 1 or total_timeout <= 0 or not 0 <= max_redirects <= 3:
        raise ValueError("Invalid transport budget")
    url = target_url(kind, target)
    started = datetime.now(UTC)
    tick = monotonic()
    metadata = FetchMetadata(request_url=str(url), started_at=started)
    body = b""
    error = None
    try:
        async with asyncio.timeout(total_timeout):
            for hop in range(max_redirects + 1):
                # Construct explicitly: never merge caller Cookie/Authorization/default params.
                request = httpx.Request(
                    "GET",
                    url,
                    headers=dict(headers or BROWSER_HEADERS),
                    extensions={
                        "timeout": {"connect": 5.0, "read": 15.0, "write": 15.0, "pool": 5.0}
                    },
                )
                response = await client.send(
                    request, auth=None, follow_redirects=False, stream=True
                )
                try:
                    metadata.http_status = response.status_code
                    metadata.retry_after_seconds = retry_after_seconds(response.headers.get("retry-after"))
                    metadata.identity_id = request.extensions.get("monitor_identity")
                    metadata.final_url = str(response.url)
                    metadata.content_type = response.headers.get("content-type")
                    if response.is_redirect:
                        location = response.headers.get("location")
                        try:
                            next_url = response.url.join(location) if location else None
                        except (ValueError, httpx.InvalidURL):
                            next_url = None
                        if next_url is None or not url_matches(kind, target, next_url):
                            error = Error(
                                code="MONITOR_REDIRECT_BLOCKED",
                                category="risk",
                                message="Redirect left the verified anonymous target",
                            )
                            break
                        if hop == max_redirects:
                            error = Error(
                                code="MONITOR_REDIRECT_LIMIT",
                                category="technical",
                                message="Redirect budget exceeded",
                            )
                            break
                        url = next_url
                        continue
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if len(chunks) + len(chunk) > max_body_bytes:
                            error = Error(
                                code="MONITOR_RESPONSE_TOO_LARGE",
                                category="technical",
                                message="Decoded response budget exceeded",
                            )
                            break
                        chunks.extend(chunk)
                    if error is None:
                        body = bytes(chunks)
                        metadata.response_sha256 = hashlib.sha256(body).hexdigest()
                    break
                finally:
                    await response.aclose()
    except (TimeoutError, httpx.TimeoutException):
        error = Error(
            code="MONITOR_FETCH_TIMEOUT",
            category="technical",
            message="HTTP request exceeded its deadline",
            retryable=True,
        )
    except httpx.HTTPError:
        error = Error(
            code="MONITOR_FETCH_FAILED",
            category="technical",
            message="HTTP transport failed",
            retryable=True,
        )
    metadata.finished_at = datetime.now(UTC)
    metadata.elapsed_ms = round((monotonic() - tick) * 1000)
    return FetchResponse(kind, target, body, metadata, error)
