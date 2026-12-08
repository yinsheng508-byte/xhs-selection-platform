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
PROFILE_LIST = "/api/store/personal/get_card_list"


@dataclass(frozen=True)
class ShopContext:
    agent_id: str
    device_id: str
    task_id: str
    shard_id: str
    attempt_id: str
    seller_id: str
    profile_user_id: str | None = None
    page_type: str = "shop_detail"
    lease_token: str = field(default="", repr=False)

    def __post_init__(self):
        if (self.page_type != "shop_detail"
                or self.profile_user_id is not None and text(self.profile_user_id, 256) is None
                or any(
            text(getattr(self, k), 256) is None
            for k in ("agent_id", "device_id", "task_id", "shard_id", "attempt_id", "seller_id")
        )):
            raise CaptureError("invalid_shop_context", "validation")

    def public(self):
        return {k: v for k, v in asdict(self).items() if k != "lease_token"}

    def matches(self, request):
        return (request.params.get("seller_id") == self.seller_id
                and (self.profile_user_id is None
                     or request.params.get("profile_user_id") == self.profile_user_id))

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


@dataclass(frozen=True)
class ProfileShopRequest(Request):
    host: str = field(default=SHOP_HOST, kw_only=True)

    @classmethod
    def from_flow(cls, url, started_at, method, context):
        try:
            u = urlsplit(url)
            if (u.scheme != "https" or u.hostname != SHOP_HOST or u.path != PROFILE_LIST
                    or u.port not in (None, 443) or u.username or u.password or u.fragment
                    or method != "GET" or context.profile_user_id is None):
                return None
            values = parse_qs(u.query, keep_blank_values=True, max_num_fields=40)
            page = values.get("page", [])
            users = values.get("app_user_id", [])
            hosts = values.get("host_id", [])
            sellers = values.get("seller_id", [])
            valid = (valid_time(started_at) and len(page) == len(users) == len(hosts) == 1
                     and len(sellers) == 1 and users == hosts == [context.profile_user_id]
                     and sellers[0] in ("", context.seller_id)
                     and page[0].isascii() and page[0].isdigit()
                     and len(page[0]) < 18)
            platform_page = int(page[0]) if valid else 0
            valid = valid and platform_page < 4096
            params = (("kind", "profile_list"), ("seller_id", context.seller_id),
                      ("profile_user_id", users[0] if users else ""),
                      ("platform_page", str(platform_page)),
                      ("page", str(platform_page + 1)))
            return cls(params, started_at, valid, host=u.hostname)
        except (ValueError, TypeError):
            return None

    @property
    def safe_url(self):
        return "https://" + self.host + PROFILE_LIST


def parse_context(value):
    if value.get("page_type") == "shop_detail":
        return ShopContext(**value)
    from xhs_platform.mobile.capture.models import Context

    return Context(**value)
