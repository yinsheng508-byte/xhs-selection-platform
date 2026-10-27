"""Bounded multi-column keysets using W01 nullable boundary semantics."""

import base64
import binascii
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Numeric, and_, cast, func, literal, or_, select, true

from xhs_platform.contracts.core import CoreError, utc_time


def decimal_row(row):
    return {
        k: format(v, "f")
        if isinstance(v, Decimal)
        else str(v)
        if isinstance(v, (int, UUID)) and not isinstance(v, bool)
        else v
        for k, v in dict(row).items()
    }


def key_boundary(columns, values, after):
    clauses = []
    equal = []
    for (col, asc), value in zip(columns, values, strict=True):
        if value is None:
            comparison = col.is_not(None) if not after else None
        else:
            comparison = col > value if asc == after else col < value
            if after:
                comparison = or_(comparison, col.is_(None))
        if comparison is not None:
            clauses.append(and_(*equal, comparison))
        equal.append(col.is_(None) if value is None else col == value)
    return or_(*clauses) if clauses else False


def paged(conn, base, columns, query, resource):
    from xhs_platform.display.service import metadata
    resource += ":" + str((conn.info.get("display_dataset") or {}).get("id", "live"))
    from xhs_platform.monitoring.versions import active_version
    resource += ':' + ((conn.info.get('display_dataset') or {}).get('calculation_version') or active_version())
    fp = hashlib.sha256(
        json.dumps(
            {"resource": resource, **query.model_dump(mode="json", exclude={"cursor", "page"})},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    reverse = False
    details=None
    if conn.info.get('display_dataset'):
        identity=next((name for name in ('platform_id','goods_id','id') if name in base.selected_columns),None)
        if identity:
            details=(base.subquery('edition_page_details'),identity)
            names=list(dict.fromkeys([identity,*(col.key for col,_ in columns)]))
            # Counts and keysets need only identity/sort/filter inputs. Fetch the
            # full native row for at most one page after selecting its identities.
            base=base.with_only_columns(*(base.selected_columns[n] for n in names),maintain_column_froms=True)
    filtered = base.cte("pagination_filtered").prefix_with("MATERIALIZED")
    columns = [(filtered.c[col.key], asc) for col, asc in columns]
    page = select(filtered)
    total_query = select(func.count()).select_from(filtered).correlate(None).scalar_subquery()
    jump_offset = literal(0)
    requested_page = getattr(query, "page", None)
    if requested_page is not None:
        if query.cursor:
            raise CoreError("INVALID_CURSOR", "validation")
        # One filtered projection/snapshot for the target page, total and range.
        # Clamp concurrent removals or an out-of-range URL to the last real page.
        last_offset = cast(
            func.floor(func.greatest(total_query - 1, 0) / query.limit) * query.limit,
            BigInteger,
        )
        jump_offset = func.least(literal((requested_page - 1) * query.limit), last_offset)
        page = page.offset(jump_offset)
    if query.cursor:
        try:
            raw = json.loads(base64.b64decode(query.cursor, altchars=b"-_", validate=True))
            if not isinstance(raw, dict):
                raise TypeError
            if (
                type(raw.get("v")) is not int
                or raw["v"] != 1
                or raw["fp"] != fp
                or raw["direction"] not in ("next", "prev")
                or not isinstance(raw["values"], list)
                or len(raw["values"]) != len(columns)
            ):
                raise ValueError
            values = []
            for (col, _), value in zip(columns, raw["values"], strict=True):
                if value is not None:
                    if not isinstance(value, str) or len(value) > 256:
                        raise ValueError
                    if isinstance(col.type, DateTime):
                        value = utc_time(value)
                    elif isinstance(col.type, BigInteger):
                        value = int(value)
                        if not 0 <= value <= 9223372036854775807:
                            raise ValueError
                    elif isinstance(col.type, Numeric):
                        value = Decimal(value)
                        maximum = Decimal("1e32") if col.key == "estimated_daily_revenue" else Decimal("1e20")
                        if not value.is_finite() or abs(value) > maximum:
                            raise ValueError
                values.append(value)
            reverse = raw["direction"] == "prev"
            page = page.where(key_boundary(columns, values, not reverse))
        except (ValueError, TypeError, KeyError, binascii.Error, InvalidOperation, UnicodeError):
            raise CoreError("INVALID_CURSOR", "validation") from None
    ordering = []
    for col, asc in columns:
        order = col.asc() if asc != reverse else col.desc()
        ordering.append(order.nulls_first() if reverse else order.nulls_last())
    page = (
        page.add_columns(literal(True).label("__pagination_present"))
        .order_by(*ordering)
        .limit(query.limit)
        .subquery("pagination_page")
    )
    prefix_query = jump_offset
    if query.cursor:
        before = key_boundary(columns, values, False)
        if not reverse:
            equal = and_(
                *(
                    col.is_(None) if value is None else col == value
                    for (col, _), value in zip(columns, values, strict=True)
                )
            )
            before = or_(before, equal)
        prefix_query = select(func.count()).select_from(filtered).where(before).scalar_subquery()
    counts = select(
        total_query.label("__pagination_total"), prefix_query.label("__pagination_prefix")
    ).subquery("pagination_counts")
    outer_ordering = []
    for col, asc in columns:
        order = page.c[col.key].asc() if asc != reverse else page.c[col.key].desc()
        outer_ordering.append(order.nulls_first() if reverse else order.nulls_last())
    # One SQL statement shares the filtered projection between page/count/range.
    result = list(
        conn.execute(
            select(page, counts)
            .select_from(counts.outerjoin(page, true()))
            .order_by(*outer_ordering)
        ).mappings()
    )
    total = result[0]["__pagination_total"]
    prefix = result[0]["__pagination_prefix"]
    rows = []
    for raw_row in result:
        row = dict(raw_row)
        present = row.pop("__pagination_present")
        row.pop("__pagination_total")
        row.pop("__pagination_prefix")
        if present:
            rows.append(row)
    if reverse:
        rows.reverse()
    start = end = 0
    if rows:
        start = prefix - len(rows) + 1 if reverse else prefix + 1
        end = start + len(rows) - 1

    if details and rows:
        relation,identity=details
        by_id={r[identity]:dict(r) for r in conn.execute(select(relation).where(
            relation.c[identity].in_([r[identity] for r in rows]))).mappings()}
        rows=[by_id[r[identity]] for r in rows]

    def cursor(row, direction):
        return base64.urlsafe_b64encode(
            json.dumps(
                {
                    "v": 1,
                    "fp": fp,
                    "direction": direction,
                    "values": [
                        None if row[col.key] is None else str(row[col.key]) for col, _ in columns
                    ],
                }
            ).encode()
        ).decode()

    return {
        **metadata(conn),
        "items": [decimal_row(row) for row in rows],
        "next_cursor": cursor(rows[-1], "next") if rows and end < total else None,
        "prev_cursor": cursor(rows[0], "prev") if rows and start > 1 else None,
        "total_count": str(total),
        "range_start": str(start),
        "range_end": str(end),
        "limit": query.limit,
        "sort": ",".join(f"{c.key}:{'asc' if a else 'desc'}" for c, a in columns),
        "queried_at": datetime.now(UTC),
    }
