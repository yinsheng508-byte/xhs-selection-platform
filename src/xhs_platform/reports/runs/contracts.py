import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from xhs_platform.contracts.core import Contract, CoreError, Identity
from xhs_platform.reports.datasets.models import ExportRequest

KINDS = {"research": "research-context", "survey": "survey-candidates",
         "analysis": "product-analysis"}
URGENCY = {"立刻": 0, "布局": 1, "可入": 2, "暂缓": 3, "通用": 4}
ROOT = Path(__file__).resolve().parents[4]


class Product(Contract):
    key: Identity
    keyword: Identity
    goods_id: Identity | None = None
    urgency: Literal["立刻", "布局", "可入", "暂缓", "通用"] = "通用"
    score: int = 0
    reason: Literal["user_selected", "survey_top10"] = "user_selected"


class RunRequest(Contract):
    kind: Literal["research", "survey", "analysis"]
    title: Identity
    date: str = Field(default_factory=lambda: datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat())
    export: dict = Field(default_factory=dict)
    all_library: bool = False
    packages: list[Path] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list, max_length=1000)
    candidate_file: Path | None = None
    previous_report_id: str | None = None
    season_plan: dict = Field(default_factory=dict)
    candidate_keywords: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def scope(self):
        from datetime import date
        date.fromisoformat(self.date)
        if self.season_plan and self.season_plan.get('date') != self.date:
            raise ValueError('Season assessment must match the requested date')
        if self.all_library and self.kind != "survey":
            raise ValueError("Full-library scope is for rule surveys")
        if self.all_library and (self.packages or self.export):
            raise ValueError("Full-library snapshot cannot be replaced by packages or filters")
        if self.kind == "analysis" and not self.products:
            raise ValueError("Analysis requires explicitly selected products")
        if len({p.key for p in self.products}) != len(self.products):
            raise ValueError("Duplicate analysis product key")
        if not self.all_library and not self.packages:
            self.export_request()
        return self

    def export_request(self, **changes):
        options = self.export | {"dataset_type": KINDS[self.kind]}
        if self.kind == "research":
            options.setdefault("direction", self.title)
        if self.kind == "analysis" and not options:
            options["title_contains"] = self.title
        if self.kind == "analysis" and not any(k in options for k in (
            "keyword", "title_contains", "goods_ids", "seller_ids", "task_id", "input_file"
        )):
            ids = [p.goods_id for p in self.products if p.goods_id]
            options["goods_ids" if ids else "title_contains"] = ids or self.products[0].keyword
        return ExportRequest.model_validate(options | changes)


def select_candidates(products):
    return [p.model_copy(update={"reason": "survey_top10"}) for p in sorted(
        products, key=lambda p: (URGENCY[p.urgency], -p.score, p.key))[:10]]


def skill_identity():
    bundle = ROOT / "skills/xuan-pin"
    lock = json.loads((bundle / "lock.json").read_text())
    for name, info in lock["package_files"].items():
        if hashlib.sha256((bundle / "package" / name).read_bytes()).hexdigest() != info["sha256"]:
            raise CoreError("SKILL_VERSION_DRIFT", "validation")
    return {"name": "xuan-pin", "version": lock["version"],
            "release_sha256": lock["release_sha256"]}


def report_contract():
    return json.loads((ROOT / "tests/fixtures/skills/xuan-pin/report-contract.json").read_text())


def validate_report(text, kind, products=1):
    """Use the frozen A01 contract, adding actual per-product count checks."""
    contract = report_contract()[kind]
    headings = [x.strip() for x in re.findall(r"^#{1,6}\s+(.+)$", text, re.M)]
    expected = contract["headings"]
    cursor = 0
    for _ in range(products if kind == "analysis" else 1):
        for heading in expected:
            while cursor < len(headings) and not (
                headings[cursor] == heading or kind == "survey" and heading in headings[cursor]
            ):
                cursor += 1
            if cursor == len(headings):
                raise CoreError("REPORT_STRUCTURE_INVALID", "validation", message=heading)
            cursor += 1
    if kind == "analysis" and any(headings.count(h) != products for h in expected):
        raise CoreError("REPORT_PRODUCT_COUNT_MISMATCH", "validation")
    sections = re.split(r'^#{1,6}\s+(.+)$', text, flags=re.M)
    for i in range(1, len(sections), 2):
        if sections[i].strip() in expected and not sections[i + 1].strip():
            raise CoreError('REPORT_EMPTY_SECTION', 'validation')
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    for row in contract.get("tables", []):
        cols = [c.strip() for c in row.strip("|").split("|")]
        if not any([c.strip() for c in line.strip("|").split("|")] == cols for line in lines):
            raise CoreError("REPORT_TABLE_INVALID", "validation")
    if kind == "survey" and not any(
        [c.strip() for c in line.strip("|").split("|")] == contract["columns"] for line in lines
    ):
        raise CoreError("REPORT_TABLE_INVALID", "validation")
    if not lines:
        raise CoreError("REPORT_TABLE_INVALID", "validation")
