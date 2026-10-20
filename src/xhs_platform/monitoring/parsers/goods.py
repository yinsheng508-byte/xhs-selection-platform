from urllib.parse import urlsplit

from xhs_platform.monitoring.models import Issue, MonitorPayload, MonitorResult
from xhs_platform.monitoring.parsers.common import ParseLimit, failure, prepare, strict_json, walk
from xhs_platform.monitoring.parsers.normalization import normalize_count, normalize_price_fen

VERSION = "goods-h5-v2"


def _object(component, key):
    value = component.get(key)
    return value if isinstance(value, dict) else {}


def _text(value):
    return value if isinstance(value, str) and value.strip() and len(value) <= 16384 else None


def parse_goods(body, goods_id=None, *, metadata=None, evidence_ref=None):
    body, target, metadata, error = prepare(
        body, goods_id, "goods", metadata, VERSION, evidence_ref
    )
    if error:
        return error
    try:
        root = strict_json(body)
        if not isinstance(root, dict):
            raise TypeError("Invalid envelope")
        metadata.business_success = (
            root.get("success") if type(root.get("success")) is bool else None
        )
        metadata.business_code = (
            root.get("error_code") if type(root.get("error_code")) is int else None
        )
        # Exact, evidenced item-scoped rejections. Unknown codes/messages still
        # stop the shared lane; no substring or HTTP-only unavailable inference.
        item_rejection = {
            (600, "item freeze"): "MONITOR_ITEM_FROZEN",
            (602, "item not found"): "MONITOR_ITEM_NOT_FOUND",
        }.get((metadata.business_code, root.get("msg"))) if isinstance(root.get("msg"), str) else None
        if metadata.http_status == 200 and metadata.business_success is False and item_rejection:
            result = failure(
                "goods", target, metadata, VERSION, item_rejection,
                category="business", evidence_ref=evidence_ref,
            )
            result.status = "unavailable"
            return result
        if metadata.business_success is not True or metadata.business_code != 0:
            return failure(
                "goods",
                target,
                metadata,
                VERSION,
                "MONITOR_UNKNOWN_BUSINESS_ERROR",
                evidence_ref=evidence_ref,
            )
        data = root.get("data")
        template = data.get("template_data") if isinstance(data, dict) else None
        if not isinstance(template, (list, dict)) or not template:
            raise ValueError("Empty template")
        matches = []
        identities = []
        for path, value in walk(template, "$.data.template_data"):
            if not isinstance(value, dict) or not isinstance(value.get("descriptionMain"), dict):
                continue
            identity = value["descriptionMain"].get("itemId")
            identities.append(identity)
            if identity == target:
                matches.append((path, value))
        if not matches:
            code = "MONITOR_IDENTITY_MISMATCH" if identities else "MONITOR_PARSE_CHANGED"
            return failure(
                "goods",
                target,
                metadata,
                VERSION,
                code,
                category="conflict" if identities else "technical",
                evidence_ref=evidence_ref,
            )
        if any(component != matches[0][1] for _, component in matches[1:]):
            return failure(
                "goods",
                target,
                metadata,
                VERSION,
                "MONITOR_COMPONENT_CONFLICT",
                category="conflict",
                evidence_ref=evidence_ref,
            )
        path, component = matches[0]
        for key in ("descriptionH5", "carouselH5"):
            alternate_id = _object(component, key).get("skuId")
            if alternate_id not in (None, target):
                return failure(
                    "goods",
                    target,
                    metadata,
                    VERSION,
                    "MONITOR_IDENTITY_MISMATCH",
                    category="conflict",
                    evidence_ref=evidence_ref,
                )
        price_h5 = _object(component, "priceH5")
        sales, issues = normalize_count(
            price_h5.get("itemAnalysisDataText"),
            "goods_cumulative_sales",
            path + ".priceH5.itemAnalysisDataText",
            exact_allowed=True,
            source_kind="display_text",
        )
        seller = _object(component, "sellerH5")
        bottom = _object(component, "bottomBarMainH5")
        seller_id = _text(seller.get("id"))
        alternate_seller = _object(bottom, "seller").get("sellerId")
        follow = _object(_object(component, "profitBarPopupH5"), "follow")
        if seller_id and any(
            identity not in (None, seller_id)
            for identity in (alternate_seller, follow.get("sellerId"))
        ):
            issues.append(
                Issue(code="SELLER_IDENTITY_CONFLICT", field="seller_id", field_path=path)
            )
            seller_id = None
        fans, fans_issues = normalize_count(
            follow.get("fansNum") if seller_id else None,
            "shop_fans",
            path + ".profitBarPopupH5.follow.fansNum",
            exact_allowed=True,
        )
        issues.extend(fans_issues)
        shop_sales, _ = normalize_count(
            seller.get("salesVolume") if seller_id else None,
            "shop_cumulative_sales", path + ".sellerH5.salesVolume",
            exact_allowed=True, source_kind="display_text",
        )
        price, price_issues = normalize_price_fen(
            bottom.get("price"), path + ".bottomBarMainH5.price"
        )
        issues.extend(price_issues)
        carousel = _object(component, "carouselH5")
        images = carousel.get("images")
        cover = None
        if isinstance(images, list) and images and isinstance(images[0], dict):
            cover = _text(images[0].get("url"))
            if cover and cover.startswith("//"):
                cover = "https:" + cover
            if cover:
                try:
                    url = urlsplit(cover)
                    if url.scheme != "https" or not url.hostname or url.username or url.password:
                        cover = None
                except ValueError:
                    cover = None
        title = _text(component["descriptionMain"].get("name"))
        shop_name = _text(seller.get("name")) if seller_id else None
        payload = MonitorPayload(
            title=title,
            seller_id=seller_id,
            shop_name=shop_name,
            cover_url=cover,
            sales=sales,
            fans=fans,
            shop_sales=shop_sales,
            price=price,
        )
        missing = [
            name
            for name, value in {
                "sales": sales.value,
                "fans": fans.value,
                "price": price.value,
                "title": title,
                "seller_id": seller_id,
                "shop_name": shop_name,
                "cover_url": cover,
            }.items()
            if value is None
        ]
        return MonitorResult(
            target_type="goods",
            target_id=target,
            response_identity=target,
            identity_source="response",
            status="partial_success" if missing or issues else "success",
            payload=payload,
            extract_source="http_structured",
            parser_version=VERSION,
            fetch_metadata=metadata,
            evidence_ref=evidence_ref,
            missing_fields=missing,
            issues=issues,
        )
    except (ValueError, TypeError, RecursionError) as exc:
        return failure(
            "goods",
            target,
            metadata,
            VERSION,
            "MONITOR_PARSE_BUDGET" if isinstance(exc, ParseLimit) else "MONITOR_PARSE_CHANGED",
            evidence_ref=evidence_ref,
        )
