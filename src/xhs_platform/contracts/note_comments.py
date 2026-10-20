"""Bounded normalized comment pages, independent of device and database runtimes."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Value(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Comment(Value):
    comment_id: str = Field(min_length=1, max_length=256)
    note_id: str = Field(min_length=1, max_length=256)
    root_comment_id: str = Field(min_length=1, max_length=256)
    parent_comment_id: str | None = Field(default=None, max_length=256)
    body_text: str | None = None
    body_completeness: Literal["complete", "missing", "oversized"] = "complete"
    user_id: str | None = Field(default=None, max_length=256)
    published_at: datetime | None = None
    likes_count: str | None = None
    replies_count: str | None = None
    replies_cursor: str | None = Field(default=None, max_length=256)
    precision: dict[str, Literal["exact", "approximate", "missing"]] = Field(default_factory=dict)
    raw_text: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def bounded(self):
        for name in ("comment_id", "note_id", "root_comment_id"):
            if not getattr(self, name).strip():
                raise ValueError("Stable identities required")
        if self.body_text is not None and len(self.body_text.encode()) > 65536:
            raise ValueError("Comment body exceeds byte limit")
        if self.body_completeness == "complete" and self.body_text is None:
            raise ValueError("Complete body requires text")
        if self.published_at and self.published_at.tzinfo is None:
            raise ValueError("Timezone required")
        for field in ("likes_count", "replies_count"):
            value = getattr(self, field)
            if value is not None and (
                not value.isascii() or not value.isdigit() or int(value) > 2**63 - 1
            ):
                raise ValueError("Decimal bigint required")
            if self.precision.get(field, "missing") == "missing" and value is not None:
                raise ValueError("Numeric precision required")
        return self


class CommentPage(Value):
    note_id: str = Field(min_length=1, max_length=256)
    kind: Literal["roots", "replies", "preload"]
    root_comment_id: str | None = Field(default=None, max_length=256)
    transport_page_key: str = Field(min_length=1, max_length=256)
    chunk_index: int = Field(default=0, ge=0)
    chunk_count: int = Field(default=1, ge=1, le=512)
    request_cursor: str | None = Field(default=None, max_length=256)
    next_cursor: str | None = Field(default=None, max_length=256)
    has_more: bool | None = None
    reported_total: str | None = Field(default=None, max_length=19, pattern=r"^[0-9]+$")
    reported_roots: str | None = Field(default=None, max_length=19, pattern=r"^[0-9]+$")
    parse_complete: bool = True
    rejected_rows: int = Field(default=0, ge=0)
    rows: list[Comment] = Field(default_factory=list, max_length=50)
    parser_version: str = "app-comments-1"

    @model_validator(mode="after")
    def scope(self):
        if self.chunk_index >= self.chunk_count:
            raise ValueError("Invalid page chunk")
        if self.kind == "replies" and not self.root_comment_id:
            raise ValueError("Reply page requires root identity")
        if any(
            r.note_id != self.note_id
            or self.kind == "replies"
            and r.root_comment_id != self.root_comment_id
            for r in self.rows
        ):
            raise ValueError("Comment identity mismatch")
        if len(self.model_dump_json().encode()) > 256 * 1024:
            raise ValueError("Comment chunk exceeds byte limit")
        return self
