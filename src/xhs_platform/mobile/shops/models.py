import json
from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qs, urlsplit

from xhs_platform.contracts.core import Contract, Identity
from xhs_platform.mobile.capture.models import CaptureError, Request, text, valid_time


class ShopScope(Contract):
    seller_id: Identity
    source_goods_id: Identity | None = None
    evidence_ref: str | None = None
    mode: str = "shop_collection"


SHOP_HOST = "mall.xiaohongshu.com"
SHOP_HOSTS = frozenset({SHOP_HOST, "mall.rnote.com"})
SHOP_LIST = "/api/store/guide/components/vision/core/shop"
SHOP_MORE = SHOP_LIST + "/loadmore"
SHOP_HEADER = "/api/store/guide/components/shop_top_region"


@dataclass(frozen=True)
class ShopContext:
    agent_id: str
    device_id: str
    task_id: str
    shard_id: str
    attempt_id: str
    seller_id: str
    page_type: str = "shop_detail"
    lease_token: str = field(default="", repr=False)

    def __post_init__(self):
        if self.page_type != "shop_detail" or any(
            text(getattr(self, k), 256) is None
            for k in ("agent_id", "device_id", "task_id", "shard_id", "attempt_id", "seller_id")
        ):
            raise CaptureError("invalid_shop_context", "validation")

    def public(self):
        return {k: v for k, v in asdict(self).items() if k != "lease_token"}

    def matches(self, request):
        return request.params.get("seller_id") == self.seller_id

    def scope_key(self, request):
        return request.params.get("seller_id")


@dataclass(frozen=True)
class ShopRequest(Request):
    host: str = field(default=SHOP_HOST, kw_only=True)

    def __post_init__(self):
        if self.host not in SHOP_HOSTS:
            raise CaptureError("invalid_shop_host", "validation")

    @classmethod
    def from_flow(cls, url, started_at, method, body):
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or u.hostname not in SHOP_HOSTS
            or u.username is not None
            or u.password is not None
            or u.netloc != u.hostname
            or u.fragment
            or u.path not in (SHOP_LIST, SHOP_MORE, SHOP_HEADER)
            or method != "POST"
        ):
            return None
        fields = {"kind": "header" if u.path == SHOP_HEADER else "list", "page": "1"}
        try:
            if len(body) > 65536:
                raise ValueError()
            if u.path == SHOP_HEADER:
                data = json.loads(body)
                fields["seller_id"] = data["common_param"]["seller_id"]
            else:
                values = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=20)
                if len(values.get("res", [])) != 1:
                    raise ValueError()
                data = json.loads(values["res"][0])
                common = data.get("common_param", data.get("commonParam", {}))
                fields["seller_id"] = common.get("seller_id", common.get("sellerId"))
                component = data.get("component_param", data.get("componentParam", {}))
                cards = component.get(
                    "mix_card_component_param", component.get("mixCardComponentParam", [])
                )
                if len(cards) != 1:
                    raise ValueError()
                page = cards[0].get("pageParam", {}).get("page", 0)
                if u.path == SHOP_MORE and (type(page) is not int or page < 1):
                    raise ValueError()
                fields["platform_page"] = str(page)
                fields["page"] = str(page + 1)
                fields["observed_sort"] = str(
                    cards[0].get("sort_type", cards[0].get("sortType", ""))
                )
            valid = valid_time(started_at) and text(fields["seller_id"], 256) is not None
        except (ValueError, KeyError, TypeError, UnicodeError):
            valid = False
        return cls(tuple(fields.items()), started_at, valid, host=u.hostname)

    @property
    def safe_url(self):
        return (
            "https://" + self.host + SHOP_HEADER
            if self.params.get("kind") == "header"
            else "https://" + self.host + SHOP_LIST
        )


def parse_context(value):
    if value.get("page_type") == "shop_detail":
        return ShopContext(**value)
    from xhs_platform.mobile.capture.models import Context

    return Context(**value)
