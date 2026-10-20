import hashlib
import json
from html.parser import HTMLParser

from pydantic import ValidationError

from xhs_platform.contracts.core import Error
from xhs_platform.monitoring.fetchers.http import MAX_BODY_BYTES, target_identity, url_matches
from xhs_platform.monitoring.models import FetchMetadata, FetchResponse, MonitorResult


class ParseLimit(ValueError):
    pass


class PageTitle(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, text):
        if self.in_title:
            self.parts.append(text)


def html_risk_code(body):
    if not body.lstrip().startswith(b"<"):
        return None
    title = PageTitle()
    title.feed(body.decode("utf-8", errors="replace"))
    text = "".join(title.parts).strip()
    # An exact page-title match, not substring scanning product text or scripts.
    if text in ("安全验证", "访问验证", "验证码", "访问受限"):
        return "SECURITY_CHALLENGE"
    if text in ("登录", "登录 - 小红书"):
        return "AUTH_REQUIRED"
    return None


def strict_json(text):
    def reject_constant(value):
        raise ValueError("Nonfinite JSON constant")

    return json.loads(text, parse_constant=reject_constant)


def walk(value, path="$", *, max_depth=64, max_nodes=25000, max_decodes=3):
    """Decode only candidate JSON strings; bounded recursion yields their provenance."""
    nodes = 0

    def visit(node, current, depth, decodes):
        nonlocal nodes
        nodes += 1
        if nodes > max_nodes or depth > max_depth:
            raise ParseLimit("JSON traversal budget exceeded")
        yield current, node
        if isinstance(node, str) and node.lstrip().startswith(("{", "[", '"')):
            if decodes >= max_decodes or len(node) > 1024 * 1024:
                raise ParseLimit("JSON string decode budget exceeded")
            try:
                decoded = strict_json(node)
            except (ValueError, RecursionError):
                return
            yield from visit(decoded, current + "::json", depth + 1, decodes + 1)
        elif isinstance(node, dict):
            for key, child in node.items():
                yield from visit(child, current + "." + key, depth + 1, decodes)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                yield from visit(child, f"{current}[{index}]", depth + 1, decodes)

    yield from visit(value, path, 0, 0)


def failure(
    kind, target, metadata, version, code, *, category="technical", risk=False, evidence_ref=None
):
    return MonitorResult(
        target_type=kind,
        target_id=target,
        status="risk" if risk else "failed",
        extract_source="http_structured" if kind == "goods" else "shop_ssr",
        parser_version=version,
        fetch_metadata=metadata,
        evidence_ref=evidence_ref,
        error=Error(
            code=code,
            category=category,
            message=code,
            retryable=code in ("MONITOR_FETCH_FAILED", "MONITOR_FETCH_TIMEOUT", "RATE_LIMITED"),
            retry_after_seconds=1800 if code == "RATE_LIMITED" else None,
        ),
    )


def prepare(body, target_id, kind, metadata, version, evidence_ref):
    if isinstance(body, FetchResponse):
        response = body
        body, target_id, metadata = response.body, response.target_id, response.metadata
        if response.target_type != kind:
            return (
                None,
                None,
                None,
                failure(kind, None, metadata, version, "MONITOR_TARGET_TYPE_MISMATCH"),
            )
        if response.error:
            result = failure(
                kind,
                target_id,
                metadata,
                version,
                response.error.code,
                category=response.error.category,
                risk=response.error.category == "risk",
                evidence_ref=evidence_ref,
            )
            result.error = response.error
            return None, None, None, result
    metadata = metadata.model_copy(deep=True) if metadata else FetchMetadata(http_status=200)
    try:
        target_id = target_identity(target_id)
    except (ValueError, ValidationError):
        return (
            None,
            None,
            None,
            failure(
                kind,
                None,
                metadata,
                version,
                "MONITOR_INVALID_INPUT",
                category="validation",
                evidence_ref=evidence_ref,
            ),
        )
    if not isinstance(body, bytes) or len(body) > MAX_BODY_BYTES:
        return (
            None,
            None,
            None,
            failure(
                kind,
                target_id,
                metadata,
                version,
                "MONITOR_RESPONSE_TOO_LARGE",
                evidence_ref=evidence_ref,
            ),
        )
    actual_hash = hashlib.sha256(body).hexdigest()
    if metadata.response_sha256 and metadata.response_sha256 != actual_hash:
        return (
            None,
            None,
            None,
            failure(
                kind,
                target_id,
                metadata,
                version,
                "MONITOR_EVIDENCE_HASH_MISMATCH",
                category="conflict",
            ),
        )
    metadata.response_sha256 = actual_hash
    status = metadata.http_status
    if status in (401, 403, 429, 461, 471):
        return (
            None,
            None,
            None,
            failure(
                kind,
                target_id,
                metadata,
                version,
                "RATE_LIMITED" if status == 429 else "AUTH_REQUIRED" if status == 401 else "MONITOR_ACCESS_BLOCKED",
                category="risk",
                risk=True,
                evidence_ref=evidence_ref,
            ),
        )
    if status != 200:
        return (
            None,
            None,
            None,
            failure(
                kind,
                target_id,
                metadata,
                version,
                "MONITOR_FETCH_FAILED"
                if status is not None and status >= 500
                else "MONITOR_HTTP_STATUS",
                evidence_ref=evidence_ref,
            ),
        )
    risk_code = html_risk_code(body)
    if risk_code:
        return (
            None,
            None,
            None,
            failure(
                kind,
                target_id,
                metadata,
                version,
                risk_code,
                category="risk",
                risk=True,
                evidence_ref=evidence_ref,
            ),
        )
    if metadata.final_url and not url_matches(kind, target_id, metadata.final_url):
        return (
            None,
            None,
            None,
            failure(
                kind,
                target_id,
                metadata,
                version,
                "MONITOR_TARGET_URL_MISMATCH",
                category="conflict",
            ),
        )
    return body, target_id, metadata, None
