"""Only explicit public goods links or typed product widgets create relations."""

import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

PUBLIC = {"www.xiaohongshu.com", "xiaohongshu.com"}


def public_goods_link(raw):
    try:
        p = urlsplit(raw.rstrip("。，,.;)）"))
        if (
            p.scheme not in {"http", "https"}
            or p.hostname not in PUBLIC
            or p.username
            or p.password
        ):
            return None
        params = parse_qs(p.query)
        goods_id = (params.get("goods_id") or params.get("goodsId") or [None])[0]
        if "/goods-detail/" in p.path:
            path_id = p.path.split("/goods-detail/", 1)[1].split("/")[0]
            if goods_id and goods_id != path_id:
                return None
            goods_id = path_id
        if not goods_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", goods_id):
            return None
        seller = (params.get("seller_id") or params.get("sellerId") or [None])[0]
        safe = {
            k: v[0]
            for k, v in params.items()
            if k in {"goods_id", "goodsId", "seller_id", "sellerId"}
        }
        return {
            "goods_id": goods_id,
            "seller_id": seller,
            "relation_type": "product_link",
            "source_field": "body_text_link",
            "source_url": urlunsplit((p.scheme, p.netloc, p.path, urlencode(safe), "")),
        }
    except ValueError:
        return None


def from_links(text):
    if not isinstance(text, str):
        return []
    result = {}
    for url in re.findall(r"https?://[^\s<>\"\[\]]+", text or ""):
        relation = public_goods_link(url)
        if relation:
            result[relation["goods_id"]] = relation
    return list(result.values())


def from_widgets(data):
    # Observed widgets are ai_chapter/image_related_search, neither proves goods.
    # Add a product-card parser only after its actual identity schema is observed.
    return []
