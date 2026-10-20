"""Recognize public product and shop links without guessing platform identities."""

from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from xhs_platform.catalog.links import goods_url, shop_url
from xhs_platform.contracts.core import CoreError, platform_id

PUBLIC_HOSTS = {"www.xiaohongshu.com", "xiaohongshu.com", "mall.xiaohongshu.com"}
SHORT_HOSTS = {"xhslink.com", "www.xhslink.com"}
GOODS_PATHS = {"goods-detail", "goods_detail", "goods"}


@dataclass(frozen=True)
class LinkTarget:
    kind: str
    platform_id: str
    canonical_url: str


def parse_link(raw: str) -> LinkTarget:
    """Only known path/query shapes are identities; title and seller names never are."""
    if not isinstance(raw, str) or len(raw) > 2048:
        raise CoreError("INVALID_MONITOR_LINK", "validation")
    try:
        parsed = urlsplit(raw.strip())
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port:
            raise ValueError
        if host not in PUBLIC_HOSTS:
            raise ValueError
        parts = [part for part in parsed.path.split("/") if part]
        query = parse_qs(parsed.query, keep_blank_values=True)
        if len(parts) >= 2 and parts[0] in GOODS_PATHS:
            kind, identity = "goods", parts[1]
        elif len(parts) >= 2 and parts[0] == "shop":
            kind, identity = "shop", parts[1]
        elif (
            host == "mall.xiaohongshu.com"
            and parsed.path == "/api/store/jpd/edith/detail/h5/toc"
            and len(query.get("item_id", [])) == 1
        ):
            kind, identity = "goods", query["item_id"][0]
        else:
            raise ValueError
        identity = platform_id(identity)
        if any(char in identity for char in ("/", "?", "#", "\\")):
            raise ValueError
        canonical = goods_url(identity) if kind == "goods" else shop_url(identity)
        if canonical is None:
            raise ValueError
        return LinkTarget(kind, identity, canonical)
    except (ValueError, TypeError):
        raise CoreError("INVALID_MONITOR_LINK", "validation") from None
