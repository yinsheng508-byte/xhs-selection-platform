"""Select platform-ordered cards, never eligible-new-goods or guessed sort order."""

from decimal import Decimal, InvalidOperation

from xhs_platform.catalog.links import goods_url, identity, native_goods_id

from .identity import successful
from .models import RankingError
from .redaction import safe_url

FLOW = "vision_waterflow_layout#SHOP_WATER_FLOW_LAYOUT"
PREFIX = "generic_double_column_item_card#"


def top_goods(body, seller_id, *, sort_type, initial=True, previous=None):
    if sort_type != "sales_qty" or (
        not initial and (not previous or previous.get("seller_id") != seller_id)
    ):
        raise RankingError("SALES_SORT_OR_FIRST_PAGE_UNPROVEN")
    successful(body)
    data = body.get("data", {})
    order = data.get("hierarchy", {}).get("structure", {}).get(FLOW)
    modules = data.get("module", {})
    if not isinstance(order, list) or not isinstance(modules, dict):
        raise RankingError("SHOP_LAYOUT_CHANGED")
    goods = list(previous["goods"]) if previous and not initial else []
    seen = {g["goods_id"] for g in goods}
    eof = False
    for key in order:
        if key not in modules:
            raise RankingError("SHOP_LAYOUT_CARD_MISSING")
        if not key.startswith(PREFIX):
            known_end = (
                key == "sd_end#SHOP_END" and modules[key].get("component_key") == "native$sd_end"
            )
            if (known_end or modules[key].get("component_key") == "dsl$sd_list_empty") and modules[
                key
            ].get("control_params", {}).get("is_load_more_end") in (True, "true"):
                if key != order[-1]:
                    raise RankingError("SHOP_EOF_CONFLICT")
                eof = True
                break
            # Unknown waterflow entries may be products; never silently move fourth to third.
            raise RankingError("SHOP_CARD_TYPE_UNKNOWN", details={"component": key})
        card = modules[key].get("content", {})
        base = card.get("baseInfo", {})
        gid, link = base.get("skuId"), base.get("link")
        if not identity(gid) or native_goods_id(link) != gid:
            raise RankingError("GOODS_IDENTITY_UNPROVEN", details={"position": len(goods) + 1})
        if base.get("sellerId", seller_id) != seller_id:
            raise RankingError("GOODS_SELLER_CONFLICT")
        if gid in seen:
            continue
        seen.add(gid)
        price = card.get("marketingInfo", {}).get("priceInfo", {}).get("expectedPrice", {})
        number = None
        try:
            if price.get("price") is not None and type(price["price"]) is not bool:
                value = Decimal(str(price["price"]))
                if value.is_finite() and value >= 0:
                    number = format(value, "f")
        except (ValueError, InvalidOperation):
            pass
        tags = card.get("tagStrategyMap", {}).get("after_price", [])
        sold = {
            str(t.get("tag_ext_info", {}).get("sold"))
            for t in tags
            if t.get("tag_ext_info", {}).get("sold") is not None
        }
        raw_sales = next(
            (
                t.get("tag_content", {}).get("content")
                for t in tags
                if "已售" in str(t.get("tag_content", {}).get("content", ""))
            ),
            None,
        )
        value = next(iter(sold)) if len(sold) == 1 else None
        exact = value is not None and value.isdecimal()
        native = safe_url(link)
        row = {
            "position": len(goods) + 1,
            "goods_id": gid,
            "itemId": base.get("itemId"),
            "title": base.get("title"),
            "price_decimal": number,
            "price_text": price.get("priceStr"),
            "price_type": price.get("priceType"),
            "currency": price.get("currency"),
            "sales_value": value if exact else None,
            "sales_text": raw_sales,
            "sales_precision": "exact" if exact else "approximate" if raw_sales else "missing",
            "observed_native_url": native,
            "derived_web_url": goods_url(gid),
            "link_status": "unchecked",
            "image_url": safe_url(base.get("image", {}).get("url", "")),
        }
        row["missing_fields"] = [k for k in ("title", "sales_text", "currency") if row[k] is None]
        if number is None and not row["price_text"]:
            row["missing_fields"].append("price")
        goods.append(row)
        eof = modules[key].get("control_params", {}).get("is_load_more_end") in (True, "true")
        if eof and key != order[-1]:
            raise RankingError("SHOP_EOF_CONFLICT")
        if len(goods) == 3:
            break
    pages = data.get("pagination", {}).get("next_pages", [])
    valid = [
        p["page"]
        for p in pages
        if p.get("seller_id") == seller_id
        and p.get("sort_type") == "sales_qty"
        and type(p.get("page")) is int
    ]
    if len(set(valid)) > 1:
        raise RankingError("SHOP_PAGINATION_AMBIGUOUS")
    return {
        "seller_id": seller_id,
        "next_page": valid[0] if valid else None,
        "goods": goods,
        "actual_top_k": len(goods),
        "eof": "verified" if eof else "unknown",
        "complete": len(goods) == 3 or eof,
        "sort_type": sort_type,
    }
