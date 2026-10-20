import re
from decimal import Decimal, InvalidOperation

from xhs_platform.contracts.core import count, money
from xhs_platform.monitoring.models import CountMetric, Issue, PriceMetric

COUNT_TEXT = re.compile(r"^(?:已售|粉丝数|粉丝)?\s*([0-9]+(?:\.[0-9]+)?)(万|千)?(\+)?$")


def normalize_count(raw, semantics, path, *, exact_allowed=False, source_kind="structured"):
    original = raw if type(raw) in (int, str) else None
    text = str(raw) if original is not None else None
    metric = CountMetric(
        raw_value=original,
        raw_text=text,
        metric_semantics=semantics,
        field_path=path,
        source_kind=source_kind,
    )
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return metric, []
    try:
        if type(raw) is int:
            value, approximate = count(raw), False
        elif isinstance(raw, str) and len(raw) <= 16384:
            match = COUNT_TEXT.fullmatch(raw.strip())
            if not match:
                raise ValueError("Unrecognized count text")
            number, unit, plus = match.groups()
            approximate = bool(unit or plus)
            scaled = Decimal(number) * {None: 1, "千": 1000, "万": 10000}[unit]
            if scaled != scaled.to_integral_value() or (not approximate and "." in number):
                raise ValueError("Fractional count")
            value = count(int(scaled))
        else:
            raise ValueError("Invalid count type or budget")
        if not approximate and not exact_allowed:
            return metric, [
                Issue(code="UNVERIFIED_COUNT_SEMANTICS", field=semantics, field_path=path)
            ]
        metric.value = value
        metric.precision = "approximate" if approximate else "exact"
        return metric, []
    except (ValueError, InvalidOperation, OverflowError):
        return metric, [Issue(code="INVALID_COUNT", field=semantics, field_path=path)]


def normalize_price_fen(raw, path):
    metric = PriceMetric(raw_value=raw if type(raw) in (int, str) else None, field_path=path)
    if raw is None:
        return metric, []
    try:
        value = money(Decimal(count(raw)) / 100)
        metric.value = value
        metric.raw_text = str(raw)
        metric.precision = "exact"
        return metric, []
    except (ValueError, InvalidOperation):
        return metric, [Issue(code="INVALID_PRICE_UNIT_OR_VALUE", field="price", field_path=path)]
