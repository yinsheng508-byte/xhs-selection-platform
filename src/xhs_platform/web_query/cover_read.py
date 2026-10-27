"""Serve only a saved monitored cover; never download or mutate it on GET."""

import hashlib
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from starlette.responses import Response

from xhs_platform.contracts.core import CoreError
from xhs_platform.monitoring.covers import MAX_BYTES, dimensions
from xhs_platform.monitoring.schema import goods_images


def cover_response(conn, goods_id, data_root: Path):
    from xhs_platform.web_query.detail import require_target

    from xhs_platform.workbench.visibility import context, cover_connection

    # Images need membership and source selection, not the full ranking query.
    if not context(conn):
        require_target(conn, "goods", goods_id)

    conn = cover_connection(conn, goods_id)
    image = (
        conn.execute(
            select(goods_images).where(
                goods_images.c.goods_id == goods_id,
                goods_images.c.download_status == "saved",
                goods_images.c.image_kind == "monitor_cover",
            )
        )
        .mappings()
        .first()
    )
    if conn.info.get('display_dataset'):
        from xhs_platform.display.schema import items
        payload=conn.scalar(select(items.c.payload).where(items.c.dataset_id==conn.info['display_dataset']['id'],items.c.target_type=='goods',items.c.platform_id==goods_id))
        image={'local_path':payload.get('cover_path'),'sha256':payload.get('cover_sha256')} if payload else None
    if not image or not image["local_path"]:
        raise HTTPException(404, "Cover unavailable")
    root = (data_root / "monitored-images").resolve()
    path = (data_root / image["local_path"]).resolve()
    mime = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(path.suffix.lower())
    if not path.is_relative_to(root) or not mime or not path.is_file():
        raise HTTPException(404, "Cover unavailable")
    try:
        with path.open("rb") as stream:
            content = stream.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES or hashlib.sha256(content).hexdigest() != image["sha256"]:
            raise ValueError
        dimensions(content, mime)
    except (OSError, ValueError, CoreError):
        raise HTTPException(404, "Cover unavailable") from None
    return Response(
        content,
        media_type=mime,
        headers={
            "X-Content-Type-Options": "nosniff",
            "ETag": f'"{image["sha256"]}"',
            "Cache-Control": "private, no-cache, must-revalidate",
        },
    )
