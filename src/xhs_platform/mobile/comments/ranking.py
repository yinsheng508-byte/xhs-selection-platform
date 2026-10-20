"""Likes-first order within the discovered keyword sample, with explicit scope."""

from xhs_platform.mobile.notes.ranking import normalized


def rank(rows, payload):
    keyword = normalized(payload["keyword"])
    result = []
    for row in {r["note_id"]: r for r in rows}.values():
        title = normalized(row.get("fields", {}).get("title"))
        # An observed keyword-search hit stays included even when its title lacks the literal.
        relevance = (
            "title_contains_keyword" if keyword and keyword in title else "keyword_search_hit"
        )
        likes = row.get("fields", {}).get("likes_count")
        precision = (
            row.get("precision", {}).get("likes_count", "missing")
            if likes is not None
            else "missing"
        )
        key = (
            likes is None,
            -int(likes) if likes is not None else 0,
            0 if precision == "exact" else 1,
            row["note_id"],
        )
        result.append(
            (
                key,
                {
                    "note_id": row["note_id"],
                    "reason": relevance,
                    "likes_count": str(likes) if likes is not None else None,
                    "likes_precision": precision,
                    "include": True,
                },
            )
        )
    result.sort(key=lambda r: r[0])
    choices = [value for _, value in result]
    for index, value in enumerate(choices):
        value["include"] = payload["scope"] == "broad" or index < payload["top"]
        value["reason"] += ";likes_first;" + (
            "priority" if index < payload.get("priority_count", 20) else "remaining"
        )
    return choices
