"""Sanitize before any evidence write, including URLs embedded in strings."""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

PRIVATE = re.compile(
    r"cookie|token|authorization|password|secret|signature|secpoison|"
    r"session.?id|trade_ext|trace|track|^x-s$|^x-t$",
    re.IGNORECASE,
)
URL = re.compile(r"(?:https?://|xhsdiscover://)[^\s<>\"']+")
SAFE_QUERY = frozenset({"seller_id", "user_id", "goods_id", "item_id", "note_id"})


def safe_url(value):
    try:
        p = urlsplit(value)
        host = p.hostname or ""
        if not host or p.username or p.password:
            return "[REDACTED_URL]"
        query = urlencode(
            [
                (k, v)
                for k, v in parse_qsl(p.query)
                if k in SAFE_QUERY and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", v)
            ]
        )
        return urlunsplit((p.scheme, p.netloc, p.path, query, ""))
    except ValueError:
        return "[REDACTED_URL]"


def clean(value):
    if isinstance(value, dict):
        return {
            str(k): "[REDACTED]" if PRIVATE.search(str(k)) else clean(v) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, str):
        return URL.sub(lambda m: safe_url(m.group()), value)
    return value
