"""Pure parser for the observed shop vision cards; no new-arrival semantics."""

from dataclasses import dataclass

from xhs_platform.catalog.links import goods_url, identity, native_goods_id
from xhs_platform.mobile.capture.models import CaptureError, Goods, Page, text
from xhs_platform.mobile.capture.parser import DEFAULTS, _check_structure, _money, decode

VERSION = "shop-vision-identity-2"


@dataclass(frozen=True)
class ShopPage(Page):
    shop: dict | None = None
    parser_version: str = VERSION

    def public(self):
        return super().public() | {"shop": self.shop}


def parse_response(
    raw,
    seller_id,
    http_status=200,
    content_type="application/json",
    encoding="identity",
    *,
    header=False,
):
    try:
        if not identity(seller_id):
            raise CaptureError("shop_identity_unverified", "conflict")
        if http_status != 200 or "json" not in content_type:
            raise CaptureError("shop_http_failed")
        body = decode(raw, encoding)
        _check_structure(body, DEFAULTS)
        if body.get("success") is not True or body.get("code", 0) != 0:
            raise CaptureError("shop_business_failed")
        data = body.get("data")
        if not isinstance(data, dict):
            raise CaptureError("shop_structure_changed")
        if header:
            found = []
            for component in data.get("components", []):
                for row in component.get("component_data", {}).get("componentVOList", []):
                    base = row.get("baseSellerInfo")
                    if base:
                        if base.get("sellerId") != seller_id:
                            raise CaptureError("shop_identity_mismatch", "conflict")
                        found.append(
                            {
                                "seller_id": seller_id,
                                "name": text(base.get("sellerName")),
                                "sales": base.get("salesQuantity"),
                                "fans": row.get("userInfo", {}).get("fansCnt"),
                            }
                        )
            if len(found) != 1:
                raise CaptureError("shop_identity_unverified", "conflict")
            return ShopPage(shop=found[0])
        module = data.get("module")
        if not isinstance(module, dict):
            raise CaptureError("shop_structure_changed")
        if not any(k.startswith("generic_double_column_item_card#") for k in module):
            raise CaptureError("shop_structure_changed")
        goods, rejected = [], 0
        for key, card in module.items():
            if not key.startswith("generic_double_column_item_card#"):
                continue
            content = card.get("content", {})
            base = content.get("baseInfo", {})
            gid = text(base.get("skuId"), 256)
            link = base.get("link")
            if not identity(gid) or native_goods_id(link) != gid:
                rejected += 1
                continue
            row_seller = seller_id if base.get("sellerId", seller_id) == seller_id else None
            # itemId is SPU here; skuId and the detail route corroborate the platform goods identity.
            tags = content.get("tagStrategyMap", {}).get("after_price", [])
            values = {
                str(t.get("tag_ext_info", {}).get("sold"))
                for t in tags
                if t.get("tag_ext_info", {}).get("sold") is not None
            }
            sales = next(iter(values)) if len(values) == 1 else None
            if sales is not None and not sales.isdecimal():
                sales = None
            raw_sales = next(
                (
                    t.get("tag_content", {}).get("content")
                    for t in tags
                    if "已售" in t.get("tag_content", {}).get("content", "")
                ),
                None,
            )
            price = _money(
                content.get("marketingInfo", {})
                .get("priceInfo", {})
                .get("expectedPrice", {})
                .get("price")
            )
            goods.append(
                Goods(
                    gid,
                    title=text(base.get("title")),
                    price=price,
                    price_text=price,
                    sales=sales,
                    sales_text=raw_sales,
                    sales_precision="exact" if sales is not None else "missing",
                    seller_id=row_seller,
                    link=goods_url(gid),
                    identity_evidence={
                        "goods_id": gid,
                        "route_goods_id": gid,
                        "goods_source": "content.baseInfo.skuId",
                        "seller_id": row_seller,
                        "seller_source": "request.seller_id+content.baseInfo.sellerId",
                        "method": "shop_context",
                        "error": None if row_seller else "SELLER_ID_CONFLICT",
                    },
                )
            )
        if len(goods) > DEFAULTS.rows:
            raise CaptureError("row_budget")
        return ShopPage(
            goods=tuple(goods),
            rejected_rows=rejected,
            parse_status="all_rows_rejected" if rejected and not goods else "success",
        )
    except (CaptureError, TypeError, AttributeError, ValueError) as error:
        reason = error.code if isinstance(error, CaptureError) else "CAPTURE_SHOP_STRUCTURE_CHANGED"
        return ShopPage(parse_status="failed", complete=False, error=reason)
