"""Bounded products/v5 decoding and parsing, without runtime side effects."""

import json
import re
import zlib
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, urlsplit

from xhs_platform.catalog.links import identity as valid_identity
from xhs_platform.catalog.links import native_goods_id, native_seller_id

from .models import CaptureError, Goods, Page, text


@dataclass(frozen=True)
class Budgets:
    body_bytes: int = 4 * 1024 * 1024
    total_text: int = 4 * 1024 * 1024
    nodes: int = 100000
    depth: int = 32
    rows: int = 1000


DEFAULTS = Budgets()
SOLD = re.compile(r"已售(\d+(?:\.\d+)?)(万)?(\+)?\Z", re.ASCII)


def _constant(_):
    raise CaptureError("invalid_json", "validation")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CaptureError("invalid_json", "validation")
        result[key] = value
    return result


def decode(raw: bytes, encoding="identity", budgets=DEFAULTS):
    if not isinstance(raw, bytes) or len(raw) > budgets.body_bytes:
        raise CaptureError("body_budget")
    if not isinstance(encoding, str):
        raise CaptureError("unsupported_encoding")
    encoding = encoding.strip().lower()
    if encoding in ("", "identity"):
        data = raw
    elif encoding in ("gzip", "deflate"):
        try:
            dec = zlib.decompressobj(31 if encoding == "gzip" else zlib.MAX_WBITS)
            data = dec.decompress(raw, budgets.body_bytes + 1)
            if len(data) > budgets.body_bytes or dec.unconsumed_tail:
                raise CaptureError("body_budget")
            if not dec.eof or dec.unused_data:
                raise CaptureError("decode_failed")
        except zlib.error:
            raise CaptureError("decode_failed") from None
    else:
        raise CaptureError("unsupported_encoding")
    try:
        return json.loads(
            data.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_constant,
            object_pairs_hook=_pairs,
        )
    except (ValueError, UnicodeError, RecursionError, InvalidOperation):
        raise CaptureError("decode_failed") from None


def _check_structure(body, budgets):
    stack = [(body, 0)]
    nodes, total_text = 0, 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > budgets.nodes or depth > budgets.depth:
            raise CaptureError("structure_budget")
        if isinstance(value, str):
            if len(value) > budgets.total_text - total_text:
                raise CaptureError("text_budget")
            try:
                for offset in range(0, len(value), 4096):
                    total_text += len(value[offset : offset + 4096].encode("utf-8"))
                    if total_text > budgets.total_text:
                        raise CaptureError("text_budget")
            except UnicodeEncodeError:
                raise CaptureError("invalid_json") from None
        elif isinstance(value, dict):
            if "_t0_truncated" in value or any(not isinstance(k, str) for k in value):
                raise CaptureError("incomplete_page")
            if len(value) * 2 + len(stack) > budgets.nodes:
                raise CaptureError("structure_budget")
            stack.extend((v, depth + 1) for pair in value.items() for v in pair)
        elif isinstance(value, list):
            if len(value) + len(stack) > budgets.nodes:
                raise CaptureError("structure_budget")
            stack.extend((v, depth + 1) for v in value)
        elif isinstance(value, Decimal):
            if not value.is_finite():
                raise CaptureError("invalid_json")
        elif value is not None and type(value) not in (int, bool):
            if type(value) is not float or not Decimal(str(value)).is_finite():
                raise CaptureError("invalid_json")


def _money(value):
    if type(value) not in (int, float, Decimal):
        return None
    try:
        number = Decimal(str(value))
        if (
            not number.is_finite()
            or number < 0
            or number >= Decimal(10) ** 16
            or number.as_tuple().exponent < -4
        ):
            return None
        return format(number, "f")
    except (InvalidOperation, ValueError):
        return None


def _sales(content):
    strategy = content.get("tag_strategy_map")
    tags = strategy.get("after_price") if isinstance(strategy, dict) else None
    sold = (
        [t for t in tags if isinstance(t, dict) and t.get("type") == "sold"]
        if isinstance(tags, list)
        else []
    )
    if len(sold) != 1 or not isinstance(sold[0].get("tag_content"), dict):
        return None, None, "missing"
    raw = text(sold[0]["tag_content"].get("content"), 256)
    match = SOLD.fullmatch(raw or "")
    if not match:
        return None, raw, "missing"
    number = Decimal(match[1]) * (10000 if match[2] else 1)
    if number != number.to_integral_value() or number > 2**63 - 1:
        return None, raw, "missing"
    return str(int(number)), raw, "approximate" if match[2] or match[3] else "exact"


def _link(value):
    raw = text(value, 4096)
    if raw is None or any(c.isspace() for c in raw):
        return None
    try:
        parsed = urlsplit(raw)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
            or parsed.port not in (None, 80, 443)
        ):
            return None
        if any(k not in {"goods_id", "item_id", "seller_id"} for k, _ in parse_qsl(parsed.query)):
            return None
        return raw
    except ValueError:
        return None


def parse(body, http_status=200, content_type="application/json", budgets=DEFAULTS):
    try:
        if type(http_status) is not int or http_status != 200:
            raise CaptureError("http_failed")
        if not isinstance(content_type, str):
            raise CaptureError("non_json")
        media = content_type.split(";", 1)[0].lower().strip()
        if media != "application/json" and not (
            media.startswith("application/") and media.endswith("+json")
        ):
            raise CaptureError("non_json")
        _check_structure(body, budgets)
        if not isinstance(body, dict):
            raise CaptureError("schema_changed")
        if (
            body.get("success") is not True
            or type(body.get("code")) not in (int, Decimal, float)
            or body["code"] != 0
        ):
            raise CaptureError("business_failure", "business")
        data = body.get("data")
        module = data.get("module") if isinstance(data, dict) else None
        rows = module.get("data") if isinstance(module, dict) else None
        if not isinstance(rows, list):
            raise CaptureError("schema_changed")
        if len(rows) > budgets.rows:
            raise CaptureError("row_budget")
        goods, rejected, missing = [], 0, Counter()
        for row in rows:
            content = row.get("content") if isinstance(row, dict) else None
            identity = text(content.get("id"), 256) if isinstance(content, dict) else None
            identity = valid_identity(identity.strip()) if identity else None
            route_id = native_goods_id(content.get("link")) if isinstance(content, dict) else None
            if identity is None or route_id is not None and route_id != identity:
                rejected += 1
                missing["goods_id"] += 1
                continue
            info = content.get("price_info")
            info = info if isinstance(info, dict) else {}
            vendor = content.get("vendor")
            vendor = vendor if isinstance(vendor, dict) else {}
            sales, sales_text, precision = _sales(content)
            price = _money(info.get("price"))
            good = Goods(
                identity.strip(),
                text(content.get("title")),
                price,
                price,
                sales=sales,
                sales_text=sales_text,
                sales_precision=precision,
                vendor_name=text(vendor.get("vendor_name")),
                seller_id=native_seller_id(vendor.get("vendor_link")),
                identity_evidence={
                    "goods_id": identity,
                    "goods_source": "content.id",
                    "route_goods_id": route_id,
                    "seller_id": native_seller_id(vendor.get("vendor_link")),
                    "seller_source": "content.vendor.vendor_link?seller_id",
                    "method": "explicit_native_route",
                    "error": None
                    if native_seller_id(vendor.get("vendor_link"))
                    else "SELLER_ID_MISSING",
                },
                link=_link(content.get("link")),
            )
            missing.update(k for k, v in good.public().items() if v is None)
            goods.append(good)
        if rows and not goods:
            return Page(
                parse_status="all_rows_rejected",
                rejected_rows=rejected,
                missing_fields=tuple(sorted(missing.items())),
                error="CAPTURE_ALL_ROWS_REJECTED",
            )
        hierarchy = data.get("hierarchy")
        common = hierarchy.get("common") if isinstance(hierarchy, dict) else None
        flags = tuple(
            (k, common.get(k) if isinstance(common, dict) and type(common.get(k)) is bool else None)
            for k in ("load_more", "pull_refresh")
        )
        return Page(
            tuple(goods),
            rejected_rows=rejected,
            missing_fields=tuple(sorted(missing.items())),
            observed_flags=flags,
        )
    except CaptureError as error:
        return Page(parse_status="failed", complete=False, error=error.code)


def parse_response(
    raw, http_status=200, content_type="application/json", encoding="identity", budgets=DEFAULTS
):
    if http_status != 200:
        return parse(None, http_status, content_type, budgets)
    try:
        return parse(decode(raw, encoding, budgets), http_status, content_type, budgets)
    except CaptureError as error:
        return Page(parse_status="failed", complete=False, error=error.code)
