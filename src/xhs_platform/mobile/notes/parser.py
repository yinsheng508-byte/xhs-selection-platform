"""Pure note projections from observed App schemas, without UI/network/DB access."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from xhs_platform.contracts.core import count
from xhs_platform.mobile.capture.models import CaptureError, text
from xhs_platform.mobile.capture.parser import DEFAULTS, _check_structure

from .codec import decode_note
from .models import Note, NotePage


def quantity(value):
    raw = str(value) if value is not None else None
    try:
        return str(count(value)), raw, "exact"
    except (ValueError, TypeError):
        pass
    if isinstance(value, str):
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([万千])?(\+)?", value)
        if match and (match[2] or match[3]):
            n = Decimal(match[1]) * {None: 1, "万": 10000, "千": 1000}[match[2]]
            if n == n.to_integral_value() and 0 <= n <= 2**63 - 1:
                return str(int(n)), raw, "approximate"
    return None, raw, "missing"


def published(value):
    try:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return datetime.fromtimestamp(value, UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def parse_note(row, level="list"):
    identity = text(row.get("id"), 256)
    if identity is None:
        return None
    user = row.get("user") if isinstance(row.get("user"), dict) else {}
    fields = {
        "title": text(row.get("title")),
        "author_id": text(user.get("userid"), 256),
        "author_name": text(user.get("nickname")),
        "published_at": published(row.get("timestamp")),
        "note_url": None,
        "detail_level": level,
    }
    raw, precision = {}, {}
    for field, path in (
        ("likes_count", "liked_count"),
        ("collects_count", "collected_count"),
        ("comments_count", "comments_count"),
    ):
        fields[field], original, precision[field] = quantity(row.get(path))
        if original is not None:
            raw[field] = original[:256]
    if row.get("timestamp") is not None:
        raw["published_at"] = str(row["timestamp"])[:128]
    from .relations import from_links

    return Note(
        identity.strip(), fields, raw, precision, product_signal=bool(from_links(row.get("desc")))
    )


def parse_list(body, http_status=200, content_type="application/json", budgets=DEFAULTS):
    try:
        if type(http_status) is not int or http_status != 200:
            raise CaptureError("http_failed")
        if not isinstance(content_type, str) or "json" not in content_type.split(";", 1)[0].lower():
            raise CaptureError("non_json")
        _check_structure(body, budgets)
        if (
            not isinstance(body, dict)
            or body.get("success") is not True
            or type(body.get("code")) is not int
            or body["code"] != 0
        ):
            raise CaptureError("business_failure", "business")
        data = body.get("data")
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise CaptureError("schema_changed")
        if len(rows) > budgets.rows:
            raise CaptureError("row_budget")
        notes, rejected, ignored = [], 0, 0
        for row in rows:
            if not isinstance(row, dict) or row.get("model_type") != "note":
                ignored += 1
                continue
            note = parse_note(row["note"]) if isinstance(row.get("note"), dict) else None
            if note is None:
                rejected += 1
            else:
                notes.append(note)
        if rejected and not notes:
            raise CaptureError("all_rows_rejected")
        return NotePage(tuple(notes), rejected_rows=rejected, ignored_rows=ignored)
    except CaptureError as error:
        return NotePage(parse_status="failed", complete=False, error=error.code)


def parse_list_response(
    raw, http_status=200, content_type="application/json", encoding="identity", budgets=DEFAULTS
):
    try:
        return parse_list(decode_note(raw, encoding, budgets), http_status, content_type, budgets)
    except CaptureError as error:
        return NotePage(parse_status="failed", complete=False, error=error.code)
