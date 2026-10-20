"""Module results reuse C1 public types; they are not persisted observations."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from xhs_platform.contracts.core import (
    Contract,
    Error,
    Identity,
    Method,
    Precision,
    Price,
    Quantity,
    Timestamp,
)

NORMALIZATION_VERSION = "monitor-numeric-v1"


class Issue(Contract):
    code: str
    field: str
    field_path: str | None = None


class CountMetric(Contract):
    value: Quantity | None = None
    raw_value: int | str | None = None
    raw_text: str | None = None
    precision: Precision = "missing"
    metric_semantics: Literal["goods_cumulative_sales", "shop_cumulative_sales", "shop_fans"]
    field_path: str | None = None
    source_kind: Literal["structured", "display_text"] = "structured"

    @model_validator(mode="after")
    def consistent_precision(self):
        if (self.value is None) != (self.precision == "missing"):
            raise ValueError("Missing precision requires null; present precision requires a value")
        if self.precision == "approximate" and not self.raw_text:
            raise ValueError("Approximate count requires its original text")
        return self


class PriceMetric(Contract):
    value: Price | None = None
    raw_value: int | str | None = None
    raw_text: str | None = None
    precision: Precision = "missing"
    currency: Literal["CNY"] = "CNY"
    unit: Literal["yuan"] = "yuan"
    source_unit: Literal["fen"] = "fen"
    price_semantics: Literal["selected_sku_price"] = "selected_sku_price"
    field_path: str | None = None

    @model_validator(mode="after")
    def consistent_precision(self):
        if (self.value is None) != (self.precision == "missing"):
            raise ValueError("Price precision and value disagree")
        return self


class FetchMetadata(Contract):
    http_status: int | None = Field(default=None, ge=100, le=599)
    request_url: str | None = None
    final_url: str | None = None
    started_at: Timestamp | None = None
    finished_at: Timestamp | None = None
    elapsed_ms: int | None = Field(default=None, ge=0)
    response_sha256: str | None = None
    content_type: str | None = None
    retry_after_seconds: int | None = Field(default=None, ge=0, le=86400)
    identity_id: str | None = None
    business_success: bool | None = None
    business_code: int | None = None


class MonitorPayload(Contract):
    title: str | None = None
    name: str | None = None
    seller_id: Identity | None = None
    shop_name: str | None = None
    cover_url: str | None = None
    sales: CountMetric
    fans: CountMetric
    shop_sales: CountMetric | None = None
    price: PriceMetric | None = None


class MonitorResult(Contract):
    contract_version: Literal["1.0"] = "1.0"
    target_type: Literal["goods", "shop"]
    target_id: Identity | None
    response_identity: Identity | None = None
    identity_source: Literal["response", "request_bound", "unknown"] = "unknown"
    status: Literal["success", "partial_success", "failed", "unavailable", "risk"]
    payload: MonitorPayload | None = None
    extract_source: Method
    parser_version: str
    normalization_version: str = NORMALIZATION_VERSION
    fetch_metadata: FetchMetadata = Field(default_factory=FetchMetadata)
    evidence_ref: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    error: Error | None = None

    @model_validator(mode="after")
    def success_requires_identity(self):
        if self.status in ("success", "partial_success") and (
            self.target_id is None or self.payload is None
        ):
            raise ValueError("Parsed success requires a target and payload")
        if self.status == "success" and self.payload.sales.value is None:
            raise ValueError("Full success requires sales")
        if self.status in ("failed", "risk", "unavailable") and self.error is None:
            raise ValueError("Non-success requires a structured error")
        return self


@dataclass(frozen=True)
class FetchResponse:
    target_type: Literal["goods", "shop"]
    target_id: str | None
    body: bytes
    metadata: FetchMetadata
    error: Error | None = None
