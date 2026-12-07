"""Profile shop cards keyed to a verified seller and one observed user route."""

import re
from dataclasses import dataclass
from typing import ClassVar

from xhs_platform.catalog.links import goods_url, identity, native_goods_id
from xhs_platform.mobile.capture.models import CaptureError, Goods, text
from xhs_platform.mobile.capture.parser import DEFAULTS, _check_structure, _money, decode
from xhs_platform.mobile.shops.parser import ShopPage


@dataclass(frozen=True)
class ProfileShopPage(ShopPage):
    event_type: ClassVar[str] = "goods_list_parsed"
    parser_version: str = "shop-profile-card-1"


def parse_profile_response(
    raw, seller_id, http_status=200, content_type="application/json", encoding="identity", *, header=False
):
    try:
        if not identity(seller_id) or http_status != 200 or "json" not in content_type:
            raise CaptureError("shop_http_failed")
        body = decode(raw, encoding)
        _check_structure(body, DEFAULTS)
        if body.get("success") is not True or body.get("code", 0) != 0:
            raise CaptureError("shop_business_failed")
        data = body.get("data")
        cards = data.get("listing_items") if isinstance(data, dict) else None
        if not isinstance(cards, list) or len(cards) > DEFAULTS.rows:
            raise CaptureError("shop_structure_changed")
        goods, rejected = [], 0
        for card in cards:
            if not isinstance(card, dict):
                rejected += 1
                continue
            gid = identity(card.get("sku_id"))
            row_seller = identity(card.get("seller_id"))
            if not gid or row_seller != seller_id or native_goods_id(card.get("link")) != gid:
                rejected += 1
                continue
            price_info = card.get("price_info") or {}
            price = _money((price_info.get("expected_price") or {}).get("price"))
            tags = (card.get("tag_strategy_map") or {}).get("after_price") or []
            sales = None
            sales_text = None
            if isinstance(tags, list):
                for tag in tags:
                    if not isinstance(tag, dict) or tag.get("type") != "sold":
                        continue
                    raw_sold = (tag.get("tag_ext_info") or {}).get("sold")
                    label = (tag.get("tag_content") or {}).get("content")
                    if isinstance(raw_sold, int) and raw_sold >= 0:
                        sales = str(raw_sold)
                    elif isinstance(label, str):
                        match = re.fullmatch(r"已售\s*([0-9]+)", label.strip())
                        sales = match[1] if match else None
                    sales_text = text(label) if isinstance(label, str) else None
                    break
            goods.append(Goods(
                gid, title=text(card.get("card_title")), price=price, price_text=price,
                sales=sales, sales_text=sales_text,
                sales_precision="exact" if sales is not None else "missing",
                seller_id=seller_id, link=goods_url(gid),
                identity_evidence={
                    "goods_id": gid, "route_goods_id": gid,
                    "goods_source": "listing_items.sku_id+link",
                    "seller_id": seller_id,
                    "seller_source": "listing_items.seller_id",
                    "method": "profile_shop_context",
                    "error": None,
                },
            ))
        if cards and not goods:
            raise CaptureError("shop_identity_unverified", "conflict")
        return ProfileShopPage(
            goods=tuple(goods), rejected_rows=rejected,
            parse_status="all_rows_rejected" if rejected and not goods else "success",
            shop={"seller_id": seller_id, "name": None, "sales": None, "fans": None}
            if goods else None,
        )
    except (CaptureError, TypeError, AttributeError, ValueError) as error:
        reason = error.code if isinstance(error, CaptureError) else "CAPTURE_SHOP_STRUCTURE_CHANGED"
        return ProfileShopPage(parse_status="failed", complete=False, error=reason)
