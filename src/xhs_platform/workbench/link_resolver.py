"""Resolve one pasted public share link before quota, target or task writes."""

import re
from time import monotonic
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from xhs_platform.contracts.core import CoreError
from xhs_platform.monitoring.links import PUBLIC_HOSTS, SHORT_HOSTS, LinkTarget, parse_link

URL_PATTERN = re.compile(r'''https?://[^\s<>"'，。！？、【】（）]+''', re.IGNORECASE)
MAX_REQUESTS = 3
TOTAL_TIMEOUT = 6.0


def extract_link(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        raise CoreError("INVALID_MONITOR_LINK", "validation")
    links = list(dict.fromkeys(u.rstrip(".,;:!?)]}") for u in URL_PATTERN.findall(raw)))
    if len(links) != 1:
        raise CoreError("INVALID_MONITOR_LINK", "validation")
    return links[0]


def checked_url(url: str, *, initial=False) -> str:
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if (p.username is not None or p.password is not None or p.port is not None
                or "\\" in url or len(url) > 8192
                or any(ord(char) < 33 or ord(char) == 127 for char in url)):
            raise ValueError
        # Old share sheets sometimes use HTTP; upgrade known short hosts locally.
        if initial and p.scheme == "http" and host in SHORT_HOSTS:
            p = p._replace(scheme="https")
        if p.scheme != "https" or host not in PUBLIC_HOSTS | SHORT_HOSTS:
            raise ValueError
        return urlunsplit(p._replace(fragment=""))
    except (ValueError, TypeError):
        raise CoreError("INVALID_MONITOR_LINK", "validation") from None


def resolve_link(raw: str, *, transport=None) -> LinkTarget:
    url = checked_url(extract_link(raw), initial=True)
    if urlsplit(url).hostname.lower() in PUBLIC_HOSTS:
        return parse_link(url)
    seen = set()
    deadline = monotonic() + TOTAL_TIMEOUT
    # Fresh client: never forward browser cookies, auth, proxy env or a response cookie.
    with httpx.Client(transport=transport, follow_redirects=False, trust_env=False) as client:
        for _ in range(MAX_REQUESTS):
            if url in seen:
                break
            seen.add(url)
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            try:
                client.cookies.clear()
                with client.stream("GET", url, timeout=min(2.0, remaining),
                                   headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"}) as response:
                    if response.status_code not in (301, 302, 303, 307, 308):
                        break
                    location = response.headers.get("location")
                    if not location:
                        break
                    url = checked_url(urljoin(url, location))
            except httpx.HTTPError:
                break
            if urlsplit(url).hostname.lower() in PUBLIC_HOSTS:
                # Identify the destination without fetching the product page or its tokens.
                return parse_link(url)
    raise CoreError("SHORT_LINK_UNAVAILABLE", "validation",
                    message="短链暂时无法解析，请稍后重试或重新复制分享链接")
