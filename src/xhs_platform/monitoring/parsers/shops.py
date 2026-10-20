import re
from html.parser import HTMLParser

from xhs_platform.monitoring.models import MonitorPayload, MonitorResult
from xhs_platform.monitoring.parsers.common import ParseLimit, failure, prepare, strict_json, walk
from xhs_platform.monitoring.parsers.normalization import normalize_count

VERSION = "shop-ssr-v2"
STATE_ASSIGNMENT = re.compile(r"^\s*window\.__SETUP_SERVER_STATE__\s*=\s*")


class StateScripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inline_script = False
        self.fragments = []
        self.states = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.inline_script = not dict(attrs).get("src")
            self.fragments = []

    def handle_data(self, data):
        if self.inline_script:
            self.fragments.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.inline_script:
            text = "".join(self.fragments)
            match = STATE_ASSIGNMENT.match(text)
            if match:
                value = text[match.end() :].strip()
                value = value.removesuffix(";")
                # Do not eval JS expressions, replace undefined, or execute external scripts.
                self.states.append(strict_json(value))
            self.inline_script = False


def parse_shop(body, seller_id=None, *, metadata=None, evidence_ref=None):
    body, target, metadata, error = prepare(
        body, seller_id, "shop", metadata, VERSION, evidence_ref
    )
    if error:
        return error
    try:
        html = StateScripts()
        html.feed(body.decode("utf-8"))
        html.close()
        if not html.states:
            return failure(
                "shop",
                target,
                metadata,
                VERSION,
                "MONITOR_SSR_STATE_MISSING",
                evidence_ref=evidence_ref,
            )
        matches = []
        saw_shop = False
        for state in html.states:
            if not isinstance(state, dict) or not isinstance(state.get("xhs_shop_home_data"), list):
                continue
            for path, value in walk(state["xhs_shop_home_data"], "$.xhs_shop_home_data"):
                if not isinstance(value, dict) or not isinstance(value.get("baseSellerInfo"), dict):
                    continue
                saw_shop = True
                if value["baseSellerInfo"].get("sellerId") == target:
                    matches.append((path, value))
        if not matches:
            if not saw_shop and all(
                isinstance(state, dict) and state.get("xhs_shop_home_data") == []
                for state in html.states
            ):
                result = failure("shop", target, metadata, VERSION, "MONITOR_SHOP_SSR_EMPTY",
                                 evidence_ref=evidence_ref)
                result.error = result.error.model_copy(
                    update={"retryable": True, "retry_after_seconds": 600}
                )
                return result
            return failure(
                "shop",
                target,
                metadata,
                VERSION,
                "MONITOR_IDENTITY_MISMATCH" if saw_shop else "MONITOR_PARSE_CHANGED",
                category="conflict" if saw_shop else "technical",
                evidence_ref=evidence_ref,
            )
        if any(value != matches[0][1] for _, value in matches[1:]):
            return failure(
                "shop",
                target,
                metadata,
                VERSION,
                "MONITOR_COMPONENT_CONFLICT",
                category="conflict",
                evidence_ref=evidence_ref,
            )
        path, value = matches[0]
        base = value["baseSellerInfo"]
        sales, issues = normalize_count(
            base.get("salesQuantity"),
            "shop_cumulative_sales",
            path + ".baseSellerInfo.salesQuantity",
            exact_allowed=True,
        )
        user = value.get("userInfo")
        user = user if isinstance(user, dict) else {}
        fans, fan_issues = normalize_count(
            user.get("fansCnt"), "shop_fans", path + ".userInfo.fansCnt", exact_allowed=True
        )
        issues.extend(fan_issues)
        name = base.get("sellerName")
        name = name if isinstance(name, str) and name.strip() and len(name) <= 16384 else None
        payload = MonitorPayload(name=name, seller_id=target, sales=sales, fans=fans)
        missing = [
            field
            for field, observed in {"sales": sales.value, "fans": fans.value, "name": name}.items()
            if observed is None
        ]
        return MonitorResult(
            target_type="shop",
            target_id=target,
            response_identity=target,
            identity_source="response",
            status="partial_success" if missing or issues else "success",
            payload=payload,
            extract_source="shop_ssr",
            parser_version=VERSION,
            fetch_metadata=metadata,
            evidence_ref=evidence_ref,
            missing_fields=missing,
            issues=issues,
        )
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        return failure(
            "shop",
            target,
            metadata,
            VERSION,
            "MONITOR_PARSE_BUDGET" if isinstance(exc, ParseLimit) else "MONITOR_SSR_JSON_CHANGED",
            evidence_ref=evidence_ref,
        )
