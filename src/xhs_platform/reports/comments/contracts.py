from uuid import UUID
from pydantic import Field
from xhs_platform.contracts.core import Contract, Identity


class ResearchRequest(Contract):
    task_id: UUID
    title: Identity = "笔记评论需求研究"
    question: str | None = Field(default=None, max_length=4096)
    previous_report_id: UUID | None = None


class Evidence(Contract):
    comment_key: Identity
    quote: str = Field(min_length=1, max_length=65536)


class Theme(Contract):
    key: Identity
    title: Identity
    summary: str = Field(min_length=1, max_length=8192)
    suggestion: str = Field(default="", max_length=8192)
    evidence: list[Evidence] = Field(min_length=1, max_length=1000)


class Assignment(Contract):
    batch_id: Identity
    reviewed: list[Identity] = Field(max_length=1000)
    themes: list[Theme] = Field(default_factory=list, max_length=100)
    notes: str = Field(default="", max_length=8192)
