"""Pure, bounded goods/shop identity rules. Constructed URLs are never access proofs."""

import re
from urllib.parse import parse_qsl, urlsplit

_ID = re.compile(r"[A-Za-z0-9_-]{1,256}\Z", re.ASCII)
POLICIES = ("identity_only", "list_only", "legacy_inline")


def identity(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def goods_url(goods_id):
    return f"https://www.xiaohongshu.com/goods-detail/{goods_id}" if identity(goods_id) else None


def shop_url(seller_id):
    return f"https://www.xiaohongshu.com/shop/{seller_id}" if identity(seller_id) else None


def _native(raw, host):
    if not isinstance(raw, str) or len(raw) > 4096 or any(c.isspace() or ord(c) < 32 for c in raw):
        return None
    try:
        url = urlsplit(raw)
        if url.scheme == "xhsdiscover" and url.netloc == host and not url.fragment:
            return url
    except ValueError:
        pass
    return None


def native_goods_id(raw):
    url = _native(raw, "goods_detail")
    return identity(url.path[1:]) if url and url.path.startswith("/") else None


def native_seller_id(raw):
    url = _native(raw, "shop_detail")
    if not url or url.path not in ("", "/"):
        return None
    try:
        values = [
            v
            for k, v in parse_qsl(url.query, keep_blank_values=True, max_num_fields=100)
            if k == "seller_id"
        ]
        return identity(values[0]) if len(values) == 1 else None
    except ValueError:
        return None


def project_links(kind, row):
    """Copy a goods/shop read row; no catalog lookups and no note fields."""
    result = dict(row)
    if kind not in ("goods", "shop", "shops"):
        return result
    meta = {}
    if kind == "goods":
        result["goods_url"] = goods_url(row.get("goods_id"))
        if result["goods_url"]:
            meta["goods_url"] = {
                "source": "constructed",
                "rule": "goods-detail-v1",
                "access_status": "unchecked",
            }
    seller_conflict = bool(
        row.get("identity_conflicts", {}).get("seller_id")
        or row.get("current_fields_meta", {}).get("seller_id_conflict")
    )
    result["shop_url"] = None if seller_conflict else shop_url(row.get("seller_id"))
    if result["shop_url"]:
        meta["shop_url"] = {
            "source": "constructed",
            "rule": "shop-v1",
            "access_status": "unchecked",
        }
    result["url_meta"] = meta
    return result


def monitor_links(kind, row):
    result = dict(row)
    # Each price keeps its own evidence time; publication/last_seen is not sampling.
    price_meta = (row.get('current_fields_meta') or {}).get('price', {})
    result['price_observed_at'] = price_meta.get('at') if row.get('current_price') is not None else None
    source = (
        {"goods_id": row["platform_id"]} if kind == "goods" else {"seller_id": row["platform_id"]}
    )
    projected = project_links(kind, row | source)
    result["url"] = projected["goods_url" if kind == "goods" else "shop_url"]
    result["shop_url"] = projected["shop_url"]
    result["url_meta"] = projected["url_meta"]
    return result
