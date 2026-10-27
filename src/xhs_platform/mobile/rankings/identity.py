"""Exact user identity and observed profile-to-shop binding, without DB side effects."""

from urllib.parse import urlsplit

from .models import RankingError
from .redaction import safe_url


def successful(body):
    if not isinstance(body, dict) or body.get("success") is not True or body.get("code", 0) != 0:
        raise RankingError("BUSINESS_RESPONSE_UNKNOWN")


def search_user(body, user_id):
    successful(body)
    users = body.get("data", {}).get("users")
    if not isinstance(users, list):
        raise RankingError("SEARCH_STRUCTURE_CHANGED")
    found = [u for u in users if isinstance(u, dict) and u.get("id") == user_id]
    if len(found) != 1:
        raise RankingError("EXACT_USER_NOT_FOUND", details={"exact_matches": len(found)})
    user = found[0]
    link = safe_url(user.get("link", ""))
    parsed = urlsplit(link)
    if parsed.scheme != "xhsdiscover" or parsed.path != "/user/user." + user_id:
        raise RankingError("PROFILE_LINK_MISMATCH")
    return {
        "userId": user_id,
        "nickname": user.get("name"),
        "red_id": user.get("red_id"),
        "profile_link": link,
        "profile_fans_text": user.get("sub_title"),
    }


def shop_header(body, seller_id=None):
    successful(body)
    found = []
    for component in body.get("data", {}).get("components", []):
        for row in component.get("component_data", {}).get("componentVOList", []):
            base = row.get("baseSellerInfo")
            if base and base.get("sellerId"):
                found.append(
                    {
                        "seller_id": base["sellerId"],
                        "name": base.get("sellerName"),
                        "fans": row.get("userInfo", {}).get("fansCnt"),
                        "sales": base.get("salesQuantity"),
                    }
                )
    if len(found) != 1:
        raise RankingError("SHOP_IDENTITY_AMBIGUOUS", details={"matches": len(found)})
    if seller_id is not None and found[0]["seller_id"] != seller_id:
        raise RankingError("SHOP_IDENTITY_CONFLICT")
    return found[0]
