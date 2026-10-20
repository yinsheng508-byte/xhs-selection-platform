from typing import Literal

from pydantic import Field, model_validator

from xhs_platform.contracts.core import Contract, Identity, Source, canonical, normalize_keyword


class Term(Contract):
    text: Identity
    source: Source
    metadata: dict = Field(default_factory=dict)
    within_scope: bool = True


class KeywordPack(Contract):
    idempotency_key: Identity
    scope: Identity
    terms: list[Term] = Field(min_length=1, max_length=2000)
    max_keywords: int = Field(default=1000, ge=1, le=2000, strict=True)
    target: int = Field(default=200, ge=1, le=10000, strict=True)
    sort_type: Literal["general", "sales", "price_asc", "price_desc"] = "general"
    max_runtime_seconds: int = Field(default=3600, ge=1, le=3600, strict=True)
    max_operations: int = Field(default=2000, ge=1, le=100000, strict=True)
    max_swipes: int = Field(default=1000, ge=1, le=100000, strict=True)
    collect_suggestions: bool = False

    @model_validator(mode="after")
    def bounded(self):
        if len(canonical(self).encode()) > 1024 * 1024:
            raise ValueError("Keyword pack exceeds byte budget")
        if self.max_swipes > self.max_operations:
            raise ValueError("Swipe budget exceeds operation budget")
        if len({normalize_keyword(t.text) for t in self.terms}) > self.max_keywords:
            raise ValueError("Keyword pack exceeds authorized total")
        allowed = {"ai_report", "platform_suggestion", "keyword_root", "user_input"}
        if any(t.source.source_type not in allowed for t in self.terms):
            raise ValueError("Invalid keyword generation source")
        if any(len(canonical(t.metadata).encode()) > 16384 for t in self.terms):
            raise ValueError("Keyword metadata exceeds budget")
        return self
