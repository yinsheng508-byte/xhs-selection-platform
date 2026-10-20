"""Safe transport classification; retain neither response headers nor remote messages."""

import math
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from xhs_platform.contracts.core import CoreError


def metadata(status, retry_after=None, *, now=None):
    now = time.time() if now is None else now
    value = {"http_status": status, "kind": "rate_limit" if status == 429 else "http"}
    if status == 429:
        until = now + 60
        if isinstance(retry_after, str) and len(retry_after) <= 128:
            try:
                seconds = int(retry_after.strip())
                server = now + seconds
            except ValueError:
                try:
                    parsed = parsedate_to_datetime(retry_after)
                    server = parsed.timestamp() if parsed.tzinfo else now
                except (ValueError, TypeError, OverflowError):
                    server = now
            try:
                representable = math.isfinite(server) and datetime.fromtimestamp(server, UTC)
            except (ValueError, OverflowError, OSError):
                representable = False
            if representable and server > now:
                until = max(until, server)
        value["retry_until"] = until
    return value


def status_error(status):
    details = status.get("failure") or {}
    code = status["last_error"]
    until = details.get("retry_until")
    delay = max(1, math.ceil(until - time.time())) if isinstance(until, (float, int)) else None
    protected = code in {"CAPTURE_SEARCH_CONFLICT", "CAPTURE_PAGE_CONFLICT", "CAPTURE_STALE_GENERATION",
                         "CAPTURE_LEASE_INVALID", "CAPTURE_RESOURCE_CHANGED"}
    return CoreError(code, "conflict" if protected else "technical", retryable=not protected,
                     retry_after_seconds=delay, target={"capture_failure": details} if details else None)
