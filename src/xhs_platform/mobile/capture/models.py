"""Local adapter values; shared C1/C2 contracts remain owned by Core."""

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlsplit

HOST = "search.xiaohongshu.com"
SEARCH_HOSTS = frozenset({HOST, "search.rnote.com"})
PATH = "/api/search/fls/products/v5"
SORT = {"general": "", "sales": "sales_qty", "price_asc": "price_asc", "price_desc": "price_desc"}
QUERY_KEYS = {"keyword", "sort", "search_id", "page", "size", "page_pos", "source", "allow_rewrite"}
VERSION = "1.0"
PARSER_VERSION = "products-v5-identity-2"


class CaptureError(Exception):
    """Only fixed machine reasons reach public errors; no raw exception strings."""

    def __init__(self, reason: str, category: str = "technical"):
        if not reason.replace("_", "").isalnum() or len(reason) > 80:
            raise ValueError("invalid_capture_reason")
        self.code = "CAPTURE_" + reason.upper()
        self.category = category
        super().__init__(self.code)

    def public(self):
        return {
            "code": self.code,
            "category": self.category,
            "message": self.code,
            "retryable": False,
            "suggested_action": "Inspect capture status and evidence before continuing",
        }


def canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def valid_time(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def text(value, limit=16384):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return None
    if any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        return None
    return value


@dataclass(frozen=True)
class Context:
    agent_id: str
    device_id: str
    task_id: str
    shard_id: str
    attempt_id: str
    keyword_id: str
    keyword: str
    sort_type: str = "general"
    page_type: str = "search_goods_results"
    lease_token: str = field(default="", repr=False)

    def __post_init__(self):
        for name in ("agent_id", "device_id", "task_id", "shard_id", "attempt_id", "keyword_id"):
            if text(getattr(self, name), 256) is None:
                raise CaptureError("invalid_context", "validation")
        if (
            text(self.keyword, 1024) is None
            or self.sort_type not in SORT
            or self.page_type != "search_goods_results"
        ):
            raise CaptureError("invalid_context", "validation")

    def public(self):
        return {key: value for key, value in asdict(self).items() if key != "lease_token"}

    def matches(self, request):
        return (
            request.params.get("keyword", "").strip() == self.keyword.strip()
            and request.params.get("sort") == SORT[self.sort_type]
        )

    def scope_key(self, request):
        return request.params.get("search_id")


@dataclass(frozen=True)
class Request:
    query: tuple[tuple[str, str], ...]
    started_at: float
    metadata_valid: bool = True
    # Subclasses already have a fourth positional transport_host; preserve that ABI.
    host: str = field(default=HOST, kw_only=True)

    def __post_init__(self):
        if type(self) is Request and self.host not in SEARCH_HOSTS:
            raise CaptureError("invalid_request_host", "validation")

    @property
    def params(self):
        return dict(self.query)

    @property
    def safe_url(self):
        return "https://" + self.host + PATH

    @classmethod
    def from_url(cls, url, started_at, method="GET"):
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or parsed.hostname not in SEARCH_HOSTS
                or parsed.port not in (None, 443)
                or parsed.path != PATH
                or method != "GET"
                or parsed.username
                or parsed.password
                or parsed.fragment
            ):
                return None
            pairs = [
                (k, v)
                for k, v in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=100)
                if k in QUERY_KEYS
            ]
        except (ValueError, TypeError):
            return None
        params = dict(pairs)
        valid = (
            valid_time(started_at)
            and len(params) == len(pairs)
            and text(params.get("keyword"), 1024) is not None
            and text(params.get("search_id"), 1024) is not None
            and params.get("sort") in SORT.values()
            and params.get("page", "").isascii()
            and params.get("page", "").isdigit()
            and len(params.get("page", "")) <= 19
            and 0 < int(params["page"]) <= 2**63 - 1
        )
        return cls(tuple(pairs), started_at, valid, host=parsed.hostname)


@dataclass(frozen=True)
class Goods:
    goods_id: str
    title: str | None = None
    price: str | None = None
    price_text: str | None = None
    price_unit: str = "CNY"
    sales: str | None = None
    sales_text: str | None = None
    sales_precision: str = "missing"
    vendor_name: str | None = None
    seller_id: str | None = None
    vendor_id: str | None = None
    link: str | None = None

    identity_evidence: dict | None = None

    def public(self):
        return asdict(self)


@dataclass(frozen=True)
class Page:
    goods: tuple[Goods, ...] = ()
    parse_status: str = "success"
    complete: bool = True
    rejected_rows: int = 0
    missing_fields: tuple[tuple[str, int], ...] = ()
    observed_flags: tuple[tuple[str, bool | None], ...] = ()
    error: str | None = None
    protocol_eof: str = "unknown"
    parser_version: str = PARSER_VERSION
    failure: dict | None = field(default=None, kw_only=True)

    @property
    def accepted(self):
        return self.parse_status == "success" and self.complete

    def public(self):
        return {
            "goods": [row.public() for row in self.goods],
            "parse_status": self.parse_status,
            "page_complete": self.complete,
            "rejected_rows": self.rejected_rows,
            "usable_rows": len(self.goods),
            "missing_fields": dict(self.missing_fields),
            "observed_flags": dict(self.observed_flags),
            "error": self.error,
            **({"failure": self.failure} if self.failure else {}),
            "protocol_eof": self.protocol_eof,
            "parser_version": self.parser_version,
        }
