"""One bounded cover image for an enrolled product."""

import hashlib
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.monitoring.schema import goods_images, goods_monitor_targets

MAX_BYTES = 5 * 1024 * 1024
MAX_DIMENSION = 12000


@dataclass(frozen=True)
class CoverFile:
    source_url: str
    relative_path: str
    sha256: str
    width: int
    height: int


def queue_cover(conn, goods_id):
    monitored = conn.scalar(
        select(goods_monitor_targets.c.id).where(
            goods_monitor_targets.c.goods_id == goods_id,
            goods_monitor_targets.c.status != "removed",
        )
    )
    if monitored is None:
        raise CoreError("MONITOR_TARGET_NOT_FOUND", "validation")
    conn.execute(
        insert(goods_images)
        .values(goods_id=goods_id, image_kind="monitor_cover", download_status="pending")
        .on_conflict_do_nothing(index_elements=["goods_id", "image_kind"])
    )


def safe_cover_url(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if (
            parts.scheme != "https"
            or parts.username
            or parts.password
            or parts.port
            or not (
                host in {"xhscdn.com", "xiaohongshu.com"}
                or host.endswith((".xhscdn.com", ".xiaohongshu.com"))
            )
        ):
            raise ValueError
    except (ValueError, TypeError):
        raise CoreError("MONITOR_COVER_URL_UNTRUSTED", "validation") from None
    return url


def dimensions(data, mime):
    if mime == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if mime == "image/webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X" and len(data) >= 30:
            return (
                int.from_bytes(data[24:27], "little") + 1,
                int.from_bytes(data[27:30], "little") + 1,
            )
        if data[12:16] == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
            return (int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
        if data[12:16] == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if mime == "image/jpeg" and data.startswith(b"\xff\xd8"):
        offset = 2
        while offset + 4 <= len(data):
            if data[offset] != 0xFF:
                break
            marker = data[offset + 1]
            length = int.from_bytes(data[offset + 2 : offset + 4], "big")
            if length < 2 or offset + 2 + length > len(data):
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3) and length >= 7:
                return (
                    int.from_bytes(data[offset + 7 : offset + 9], "big"),
                    int.from_bytes(data[offset + 5 : offset + 7], "big"),
                )
            offset += 2 + length
    raise CoreError("MONITOR_COVER_INVALID_IMAGE", "validation")


async def fetch_cover(client: httpx.AsyncClient, goods_id: str, url: str, data_root: Path):
    safe_cover_url(url)
    async with client.stream("GET", url, follow_redirects=False) as response:
        if response.status_code in (401, 403, 429, 461, 471):
            raise CoreError("MONITOR_COVER_ACCESS_RESTRICTED", "risk")
        if response.status_code != 200:
            raise CoreError("MONITOR_COVER_FETCH_FAILED", "technical")
        mime = response.headers.get("content-type", "").split(";", 1)[0].lower()
        extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(mime)
        if extension is None:
            raise CoreError("MONITOR_COVER_INVALID_MIME", "validation")
        if int(response.headers.get("content-length", "0")) > MAX_BYTES:
            raise CoreError("MONITOR_COVER_TOO_LARGE", "validation")
        chunks, size = [], 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_BYTES:
                raise CoreError("MONITOR_COVER_TOO_LARGE", "validation")
            chunks.append(chunk)
    data = b"".join(chunks)
    width, height = dimensions(data, mime)
    if not (0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION):
        raise CoreError("MONITOR_COVER_INVALID_IMAGE", "validation")
    name = hashlib.sha256(goods_id.encode()).hexdigest()[:24]+"-"+hashlib.sha256(data).hexdigest()
    relative = Path("monitored-images") / name / f"cover.{extension}"
    target = data_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return CoverFile(url, str(relative), hashlib.sha256(data).hexdigest(), width, height)


def record_cover(conn, goods_id, result: CoverFile | None = None, error_code=None):
    values = (
        {
            "source_url": result.source_url,
            "local_path": result.relative_path,
            "sha256": result.sha256,
            "width": result.width,
            "height": result.height,
            "download_status": "saved",
            "error_code": None,
        }
        if result
        else {
            "download_status": "missing_url" if error_code == "MISSING_URL" else "failed",
            "error_code": error_code or "MONITOR_COVER_FETCH_FAILED",
        }
    )
    changed = conn.scalar(
        update(goods_images)
        .where(goods_images.c.goods_id == goods_id)
        .values(**values)
        .returning(goods_images.c.id)
    )
    if changed is None:
        raise CoreError("MONITOR_COVER_NOT_QUEUED", "conflict")
    return values["download_status"]
