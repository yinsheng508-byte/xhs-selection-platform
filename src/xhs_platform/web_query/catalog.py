"""Catalog filtering, consistent counts and bidirectional keyset pagination."""

import base64
import binascii
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import BigInteger, Numeric, and_, func, or_, select

from xhs_platform.catalog.links import project_links
from xhs_platform.catalog.store import TABLES
from xhs_platform.contracts.core import CoreError, count, utc_time


class CatalogQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=50, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=2048)
    text: str | None = Field(default=None, max_length=256)
    include_pending: bool = False
    include_deleted: bool = False
    seller_id: str | None = Field(default=None, min_length=1, max_length=256)
    sales_min: int | None = Field(default=None, ge=0, le=9223372036854775807)
    sales_max: int | None = Field(default=None, ge=0, le=9223372036854775807)
    fans_min: int | None = Field(default=None, ge=0, le=9223372036854775807)
    fans_max: int | None = Field(default=None, ge=0, le=9223372036854775807)
    sales_precision: Literal["exact", "approximate", "missing"] | None = None
    seen_from: datetime | None = None
    seen_to: datetime | None = None
    sort_by: Literal["last_seen_at", "current_sales", "current_price", "current_fans"] = (
        "last_seen_at"
    )
    sort_direction: Literal["asc", "desc"] = "desc"

    @model_validator(mode="after")
    def ranges(self):
        for low, high in [(self.sales_min, self.sales_max), (self.fans_min, self.fans_max)]:
            if low is not None and high is not None and low > high:
                raise ValueError("Inverted range")
        for key in ("seen_from", "seen_to"):
            if (value := getattr(self, key)) is not None:
                setattr(self, key, utc_time(value))
        if self.seen_from and self.seen_to and self.seen_from > self.seen_to:
            raise ValueError("Inverted time range")
        return self


def fingerprint(kind, query):
    data = {"kind": kind, **query.model_dump(mode="json", exclude={"cursor"})}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def boundary(column, id_column, value, row_id, ascending, after):
    """Compare a (nullable value, unique id) in display order, NULLS LAST."""
    greater = ascending == after
    id_cmp = id_column > row_id if greater else id_column < row_id
    if value is None:
        tie = and_(column.is_(None), id_cmp)
        return tie if after else or_(column.is_not(None), tie)
    comparison = column > value if greater else column < value
    expr = or_(comparison, and_(column == value, id_cmp))
    return or_(expr, column.is_(None)) if after else expr


def cursor_for(kind, query, row, direction):
    value = row[query.sort_by]
    payload = {
        "v": 1,
        "kind": kind,
        "fp": fingerprint(kind, query),
        "direction": direction,
        "value": None if value is None else str(value),
        "null": value is None,
        "id": str(row["id"]),
    }
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def decode_cursor(kind, query):
    try:
        raw = base64.b64decode(query.cursor, altchars=b"-_", validate=True)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError
        if set(data) == {"at", "id"}:
            # Core's existing cursors remain valid only in their original default order.
            if query.sort_by != "last_seen_at" or query.sort_direction != "desc":
                raise ValueError
            row_id = count(data["id"])
            if not 1 <= row_id <= 9223372036854775807:
                raise ValueError
            return utc_time(data["at"]), row_id, "next"
        if (
            type(data.get("v")) is not int
            or data.get("v") != 1
            or data.get("kind") != kind
            or data.get("fp") != fingerprint(kind, query)
            or data.get("direction") not in ("next", "prev")
            or type(data.get("null")) is not bool
        ):
            raise ValueError
        row_id = count(data["id"])
        if row_id < 1 or row_id > 9223372036854775807:
            raise ValueError
        value = data["value"]
        if data["null"] != (value is None):
            raise ValueError
        if value is not None:
            if not isinstance(value, str):
                raise ValueError
            if query.sort_by == "last_seen_at":
                value = utc_time(value)
            elif query.sort_by == "current_price":
                value = Decimal(value)
                if not value.is_finite() or value < 0 or value >= Decimal("1e16"):
                    raise ValueError
            else:
                value = count(value)
                if value > 9223372036854775807:
                    raise ValueError
        return value, row_id, data["direction"]
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error, InvalidOperation):
        raise CoreError("INVALID_CURSOR", "validation") from None


def filtered_query(kind, query):
    if kind not in TABLES:
        raise CoreError("INVALID_PAYLOAD", "validation")
    table = TABLES[kind]
    allowed = {
        "goods": {"last_seen_at", "current_sales", "current_price"},
        "shop": {"last_seen_at", "current_sales", "current_fans"},
        "note": {"last_seen_at"},
    }
    if query.sort_by not in allowed[kind]:
        raise CoreError("INVALID_SORT", "validation")
    if (
        (kind != "shop" and (query.fans_min is not None or query.fans_max is not None))
        or (kind != "goods" and query.seller_id is not None)
        or (
            kind == "note"
            and any(
                v is not None for v in (query.sales_min, query.sales_max, query.sales_precision)
            )
        )
    ):
        raise CoreError("INVALID_FILTER", "validation")
    conditions = []
    if kind in ("goods", "shop") and not query.include_deleted:
        conditions.append(table.c.deleted_at.is_(None))
    if kind == "goods" and not query.include_pending:
        conditions.append(table.c.qualification_status == "qualified")
    if query.text:
        escaped = query.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        column = table.c.name if kind == "shop" else table.c.title
        conditions.append(column.ilike("%" + escaped + "%", escape="\\"))
    if query.seller_id:
        conditions.append(table.c.seller_id == query.seller_id)
    for field, low, high in (
        ("current_sales", query.sales_min, query.sales_max),
        ("current_fans", query.fans_min, query.fans_max),
    ):
        if low is not None:
            conditions.append(table.c[field] >= low)
        if high is not None:
            conditions.append(table.c[field] <= high)
    if query.sales_precision:
        conditions.append(table.c.sales_precision == query.sales_precision)
    if query.seen_from:
        conditions.append(table.c.last_seen_at >= query.seen_from)
    if query.seen_to:
        conditions.append(table.c.last_seen_at <= query.seen_to)
    return table, select(table).where(*conditions)


def query_catalog(conn, kind, query):
    table, base = filtered_query(kind, query)
    column = table.c[query.sort_by]
    ascending = query.sort_direction == "asc"
    page = base
    reverse = False
    if query.cursor:
        value, row_id, direction = decode_cursor(kind, query)
        reverse = direction == "prev"
        page = page.where(boundary(column, table.c.id, value, row_id, ascending, not reverse))
    order = column.asc() if ascending != reverse else column.desc()
    order = order.nulls_first() if reverse else order.nulls_last()
    id_order = table.c.id.asc() if ascending != reverse else table.c.id.desc()
    rows = [
        dict(r)
        for r in conn.execute(page.order_by(order, id_order).limit(query.limit + 1)).mappings()
    ][: query.limit]
    if reverse:
        rows.reverse()
    total = conn.scalar(select(func.count()).select_from(base.subquery()))
    start = end = 0
    if rows:
        before = boundary(
            column, table.c.id, rows[0][query.sort_by], rows[0]["id"], ascending, False
        )
        start = conn.scalar(select(func.count()).select_from(base.where(before).subquery())) + 1
        end = start + len(rows) - 1
    previous = cursor_for(kind, query, rows[0], "prev") if rows and start > 1 else None
    next_ = cursor_for(kind, query, rows[-1], "next") if rows and end < total else None
    for row in rows:
        for key, value in row.items():
            if value is not None and isinstance(table.c[key].type, (BigInteger, Numeric)):
                row[key] = str(value)
            elif isinstance(value, datetime):
                row[key] = value.astimezone(UTC).isoformat()
    return {
        "items": [project_links(kind, row) for row in rows],
        "next_cursor": next_,
        "prev_cursor": previous,
        "total_count": str(total),
        "range_start": str(start),
        "range_end": str(end),
        "limit": query.limit,
        "sort": f"{query.sort_by}:{query.sort_direction}",
        "queried_at": datetime.now(UTC).isoformat(),
    }
