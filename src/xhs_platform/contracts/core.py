import hashlib
import json
import re
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from .note_detail import NoteDetail
from .note_comments import CommentPage


def platform_id(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("A nonempty text platform identity is required")
    return value.strip()


def count(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("A nonnegative integer is required")  # noqa: TRY004 -- Pydantic validation
    if isinstance(value, str) and not re.fullmatch(r"[0-9]+", value):
        raise ValueError("A decimal integer is required")
    value = int(value)
    if not 0 <= value <= 2**63 - 1:
        raise ValueError("Quantity outside bigint range")
    return value


def money(value):
    if isinstance(value, (bool, float)) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Price requires a decimal string")  # noqa: TRY004 -- Pydantic validation
    try:
        value = Decimal(value)
    except InvalidOperation:
        raise ValueError("Invalid decimal price") from None
    if (
        not value.is_finite()
        or value < 0
        or value >= Decimal("1e16")
        or value.normalize().as_tuple().exponent < -4
    ):
        raise ValueError("Price outside numeric(20,4) range")
    return value


def utc_time(value):
    if not isinstance(value, (datetime, str)):
        raise ValueError("Timestamp requires ISO8601 text or datetime")
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp requires timezone")
    return value.astimezone(UTC)


Identity = Annotated[str, BeforeValidator(platform_id)]
Quantity = Annotated[int, BeforeValidator(count)]
Price = Annotated[Decimal, BeforeValidator(money)]
Timestamp = Annotated[datetime, BeforeValidator(utc_time)]
Entity = Literal["goods", "shop", "note"]
Precision = Literal["exact", "approximate", "missing"]
Method = Literal["app_capture", "app_detail", "http_structured", "shop_ssr", "browser_dom"]


def normalize_keyword(value: str):
    return " ".join(unicodedata.normalize("NFKC", platform_id(value)).split())


def canonical(value):
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Source(Contract):
    source_type: Literal[
        "keyword_search",
        "shop_collection",
        "note_relation",
        "goods_shop",
        "manual_link",
        "user_input",
        "ai_report",
        "keyword_root",
        "platform_suggestion",
    ]
    source_ref: Identity
    keyword_id: int | None = None
    sort_type: Literal["general", "sales", "price_asc", "price_desc"] | None = None

    def key(self, entity_type, entity_id, task_id=None):
        return digest(
            dict(
                entity_type=entity_type,
                entity_platform_id=entity_id,
                task_id=str(task_id) if task_id else None,
                **self.model_dump(),
            )
        )


class Origin(Contract):
    agent_id: UUID
    attempt_id: UUID
    device_id: Identity
    capture_session_id: Identity | None = None
    generation: int = Field(default=0, ge=0)
    request_page_key: Identity | None = None


NUMERIC = {"sales", "fans", "likes_count", "collects_count", "comments_count"}
FIELDS = {
    "goods": {"title", "goods_url", "seller_id", "sales", "price", "fans"},
    "shop": {"name", "shop_url", "sales", "fans"},
    "note": {
        "title",
        "note_url",
        "author_id",
        "author_name",
        "published_at",
        "detail_level",
        "likes_count",
        "collects_count",
        "comments_count",
        "note_detail",
        "note_comment_page",
    },
}


class Observation(Contract):
    observation_key: Identity
    entity_type: Entity
    entity_platform_id: Identity
    observed_at: Timestamp
    collector_type: Method
    origin: Origin | None = None
    parser_version: Identity
    normalization_version: Identity = "numeric-v1"
    fields: dict = Field(default_factory=dict)
    raw_text: dict[str, str] = Field(default_factory=dict)
    precision: dict[str, Precision] = Field(default_factory=dict)
    field_status: dict[str, Literal["missing", "present"]] = Field(default_factory=dict)
    source: Source
    evidence_ref: UUID | None = None

    @model_validator(mode="after")
    def validate_fields(self):
        if set(self.fields) - FIELDS[self.entity_type]:
            raise ValueError("Unknown entity field")
        if set(self.field_status) - set(self.fields) or set(self.precision) - set(self.fields):
            raise ValueError("Metadata must reference reported fields")
        for name, value in list(self.fields.items()):
            state = self.field_status.get(name, "missing" if value is None else "present")
            if (value is None) != (state == "missing"):
                raise ValueError("Missing status must have null value")
            self.field_status[name] = state
            if name in NUMERIC or name == "price":
                precision = self.precision.get(name)
                if precision is None or (value is None) != (precision == "missing"):
                    raise ValueError("Numeric fields require consistent precision")
                if value is not None:
                    self.fields[name] = str(money(value)) if name == "price" else str(count(value))
                if precision == "approximate" and not self.raw_text.get(name):
                    raise ValueError("Approximate values require raw text")
            elif name == "note_comment_page" and value is not None:
                page = CommentPage.model_validate(value)
                if self.entity_type != "note" or page.note_id != self.entity_platform_id or self.collector_type != "app_capture":
                    raise ValueError("Comment page requires matching note and capture method")
                self.fields[name] = page.model_dump(mode="json")
            elif name == "note_detail" and value is not None:
                detail = NoteDetail.model_validate(value)
                if self.entity_type != "note" or detail.verified_note_id != self.entity_platform_id or self.collector_type != "app_detail":
                    raise ValueError("Note detail requires matching identity and method")
                self.fields[name] = detail.model_dump(mode="json")
            elif value is not None:
                if name.endswith("_id"):
                    self.fields[name] = platform_id(value)
                elif name == "published_at":
                    self.fields[name] = utc_time(value).isoformat()
                elif not isinstance(value, str):
                    raise ValueError("Text fields must be strings")
        if self.fields.get("detail_level") not in (None, "list", "detail"):
            raise ValueError("Invalid detail level")
        return self


class Error(Contract):
    code: str
    category: Literal["validation", "technical", "risk", "business", "conflict"]
    message: str
    retryable: bool = False
    retry_after_seconds: int | None = None
    task_id: str | None = None
    shard_id: str | None = None
    attempt_id: str | None = None
    target: dict | None = None
    evidence_ref: str | None = None
    suggested_action: str = "Read state and correct the cause before retrying"

    @model_validator(mode="after")
    def enforce_known_risk_policy(self):
        if self.code in ("AUTH_REQUIRED", "CAPTCHA_REQUIRED", "SECURITY_CHALLENGE"):
            self.category = "risk"
            self.retryable = False
            self.retry_after_seconds = None
        elif self.code in ("RATE_LIMITED", "MONITOR_RATE_LIMITED"):
            self.category = "risk"
            self.retryable = True
            self.retry_after_seconds = 1800
        return self


class CoreError(Exception):
    def __init__(self, code, category="conflict", message=None, **context):
        self.error = Error(code=code, category=category, message=message or code, **context)
        super().__init__(code)

    def json(self):
        return self.error.model_dump(mode="json")
