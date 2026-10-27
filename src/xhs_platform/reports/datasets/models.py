from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from xhs_platform.contracts.core import Contract, Identity, Price, Quantity, Timestamp

DatasetType = Literal["research-context", "survey-candidates", "product-analysis"]
SECTIONS = (
    "goods", "shops", "keywords", "source_hits", "collection_observations",
    "projection_inputs", "monitor_targets", "monitor_observations", "growth_metrics",
    "metric_inputs", "rankings", "evidence", "notes",
    "external_observations", "external_projection_inputs",
)


class ExportRequest(Contract):
    stage: Literal['candidate','published'] = 'candidate'
    dataset_id: UUID | None = None
    dataset_type: DatasetType
    direction: Identity | None = None
    input_file: Path | None = None
    sheet: Identity | None = None
    batch_id: Identity | None = None
    keyword: Identity | None = None
    title_contains: Identity | None = None
    task_id: UUID | None = None
    goods_ids: list[Identity] = Field(default_factory=list, max_length=1000)
    seller_ids: list[Identity] = Field(default_factory=list, max_length=1000)
    sales_min: Quantity | None = None
    price_max: Price | None = None
    discovered_from: Timestamp | None = None
    discovered_to: Timestamp | None = None
    history_from: Timestamp | None = None
    history_to: Timestamp | None = None
    history_days: int = Field(default=30, ge=1, le=3650)
    as_of: Timestamp | None = None
    limit: int = Field(default=1000, ge=1, le=10000)
    related_limit: int = Field(default=20000, ge=1, le=200000)
    max_bytes: int = Field(default=100 * 1024 * 1024, ge=1024, le=1024 * 1024 * 1024)
    allow_partial: bool = False
    mode: Literal["full", "catalog-only"] = "full"
    format: Literal["json", "csv", "markdown"] = "json"

    @model_validator(mode="after")
    def validate_scope(self):
        if self.stage=='published' and (not self.dataset_id or self.input_file or self.mode!='full'):
            raise ValueError('Published export requires an actual dataset_id and full database mode')
        if self.stage!='published' and self.dataset_id:
            raise ValueError('dataset_id is only valid for published exports')
        if self.dataset_type == "research-context" and not self.direction:
            raise ValueError("Research requires a direction")
        # An unmatched research direction produces empty internal context, not the entire catalog.
        scope = any(getattr(self, k) is not None for k in (
            "keyword", "title_contains", "task_id", "sales_min", "price_max",
            "discovered_from", "discovered_to",
        )) or bool(self.goods_ids or self.seller_ids)
        if self.dataset_type != "research-context" and not scope and not self.input_file:
            raise ValueError("An explicit object or filter scope is required")
        for a, b in ((self.discovered_from, self.discovered_to),
                     (self.history_from, self.history_to)):
            if a and b and a >= b:
                raise ValueError("Time ranges must be increasing [from, to)")
        self.goods_ids = sorted(set(self.goods_ids))
        self.seller_ids = sorted(set(self.seller_ids))
        return self


def empty_sections():
    return {name: [] for name in SECTIONS}
