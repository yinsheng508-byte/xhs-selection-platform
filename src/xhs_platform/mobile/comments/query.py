from sqlalchemy import select

from .persistence import page_history, rows_from_history
from .schema import comments
from .service import summary


def read_comments(conn, note_id, *, task_id=None, after=None, limit=50):
    if task_id:
        values = list(rows_from_history(page_history(conn, task_id, note_id)).values())
        values.sort(key=lambda x: x["comment_id"])
        values = [v for v in values if after is None or v["comment_id"] > after]
        selected = values[: limit + 1]
    else:
        query = select(comments).where(comments.c.note_id == note_id)
        if after:
            query = query.where(comments.c.comment_id > after)
        selected = [
            dict(
                r["fields_json"],
                observed_at=r["last_seen_at"].isoformat(),
                field_observations=r["fields_meta"],
            )
            for r in conn.execute(query.order_by(comments.c.comment_id).limit(limit + 1)).mappings()
        ]
    return {
        "note_id": note_id,
        "items": selected[:limit],
        "next_cursor": selected[limit - 1]["comment_id"] if len(selected) > limit else None,
        "scope": "task_observations" if task_id else "latest_projection",
        "coverage": summary(conn, task_id) if task_id else None,
    }
