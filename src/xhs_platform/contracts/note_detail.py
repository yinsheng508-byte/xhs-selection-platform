"""Optional typed note detail inside existing observation JSON; absent means unchanged C1."""

from datetime import UTC, datetime
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Value(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Media(Value):
    kind: Literal["image", "video_cover"] = "image"
    url: str = Field(max_length=4096)
    width: int | None = Field(default=None, ge=1, strict=True)
    height: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def public_url(self):
        p = urlsplit(self.url)
        if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password:
            raise ValueError("Public media URL required")
        return self


class GoodsRelation(Value):
    goods_id: str = Field(min_length=1, max_length=256)
    seller_id: str | None = Field(default=None, min_length=1, max_length=256)
    relation_type: Literal["product_link", "product_card"]
    source_field: Literal["body_text_link", "widgets_product_card"]
    source_url: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def explicit_identity(self):
        self.goods_id = self.goods_id.strip()
        if not self.goods_id or self.seller_id is not None and not self.seller_id.strip():
            raise ValueError("Stable relation identities required")
        if self.seller_id:
            self.seller_id = self.seller_id.strip()
        if self.relation_type == "product_link":
            if not self.source_url or self.source_field != "body_text_link":
                raise ValueError("Explicit product link evidence required")
            p = urlsplit(self.source_url)
            q = parse_qs(p.query)
            identity = (q.get("goods_id") or q.get("goodsId") or [None])[0]
            if "/goods-detail/" in p.path:
                path_id = p.path.split("/goods-detail/", 1)[1].split("/")[0]
                if identity and identity != path_id:
                    raise ValueError("Conflicting product link identity")
                identity = path_id
            if (
                p.scheme not in {"http", "https"}
                or p.hostname not in {"xiaohongshu.com", "www.xiaohongshu.com"}
                or p.username
                or p.password
                or identity != self.goods_id
            ):
                raise ValueError("Product link identity mismatch")
        elif self.source_field != "widgets_product_card":
            raise ValueError("Product card evidence required")
        return self


class NoteDetail(Value):
    verified_note_id: str = Field(min_length=1, max_length=256)
    body_text: str | None = None
    body_completeness: Literal["unknown", "complete", "missing", "oversized"] = "unknown"
    topics: list[str] = Field(default_factory=list, max_length=50)
    media: list[Media] = Field(default_factory=list, max_length=20)
    goods_relations: list[GoodsRelation] = Field(default_factory=list, max_length=50)
    source_kind: Literal["app_search_cache", "app_detail_response"]
    source_observed_at: datetime
    source_request_page_key: str = Field(min_length=1, max_length=256)
    detail_verified_at: datetime
    detail_identity_method: Literal["expected_note_widgets_request"] = (
        "expected_note_widgets_request"
    )

    @model_validator(mode="after")
    def bounded(self):
        if self.source_observed_at.tzinfo is None or self.detail_verified_at.tzinfo is None:
            raise ValueError("Note detail timestamps require timezone")
        if self.detail_verified_at < self.source_observed_at:
            raise ValueError("Detail verification precedes source")
        self.source_observed_at = self.source_observed_at.astimezone(UTC)
        self.detail_verified_at = self.detail_verified_at.astimezone(UTC)
        if self.body_text is not None and len(self.body_text.encode()) > 65536:
            raise ValueError("Body exceeds byte budget; explicitly report oversized")
        if self.body_completeness == "complete" and self.body_text is None:
            raise ValueError("Complete body requires text")
        if any(len(topic) > 256 for topic in self.topics):
            raise ValueError("Topic exceeds text budget")
        return self
