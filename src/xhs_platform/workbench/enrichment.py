"""Current-round reuse and attributable shop fields from a real product response."""

from datetime import timedelta

from sqlalchemy import func, select

from xhs_platform.db.catalog_schema import evidence_files, shops
from xhs_platform.monitoring.models import FetchMetadata, MonitorPayload, MonitorResult
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.parsers.goods import parse_goods
from xhs_platform.monitoring.runs import latest_slot
from xhs_platform.monitoring.targets import KEYS


def cached(conn, kind, pid, at=None):
    at = at or conn.scalar(select(func.clock_timestamp()))
    floor = max(latest_slot(at), at - timedelta(hours=24))
    obs = OBS[kind]
    condition = [
        obs.c[KEYS[kind]] == pid,
        obs.c.origin == "native_monitor",
        obs.c.fetch_status.in_(("success", "partial_success")),
        obs.c.sales_value.is_not(None),
        obs.c.producer_observed_at >= floor,
        obs.c.producer_observed_at <= at,
    ]
    if kind == "shop":
        condition.append(obs.c.sales_precision == "exact")
        from xhs_platform.monitoring.versions import active_version
        if active_version().startswith('monitor-growth-v3'):
            condition.extend([obs.c.fans_value.is_not(None),obs.c.parser_version.like('shop-ssr-v%')])
            return conn.scalar(select(obs.c.id).where(*condition).limit(1)) is not None
        fans = conn.execute(
            select(shops.c.current_fans, shops.c.fans_observed_at).where(shops.c.seller_id == pid)
        ).first()
        if (
            not fans
            or fans.current_fans is None
            or not fans.fans_observed_at
            or fans.fans_observed_at < floor
        ):
            return False
    return conn.scalar(select(obs.c.id).where(*condition).limit(1)) is not None


def embedded_shop(conn, seller_id, data_root):
    """Use the original response's time; cached reads never create fake fetches."""
    obs = OBS["goods"]
    from xhs_platform.monitoring.versions import active_version
    if active_version().startswith('monitor-growth-v3'):
        # Embedded shop counts are not calibrated as equivalent to the SSR series.
        # Keep SSR collection independent instead of creating a false cache hit.
        return None
    at = conn.scalar(select(func.clock_timestamp()))
    rows = conn.execute(
        select(obs, evidence_files.c.relative_path)
        .join(evidence_files, obs.c.evidence_ref == evidence_files.c.id)
        .where(
            obs.c.seller_id == seller_id,
            obs.c.origin == "native_monitor",
            obs.c.producer_observed_at >= max(latest_slot(at), at - timedelta(minutes=9)),
            obs.c.fetch_status.in_(("success", "partial_success")),
        )
        .order_by(obs.c.id.desc())
        .limit(5)
    ).mappings()
    for row in rows:
        path = (data_root / row["relative_path"]).resolve()
        if not path.is_relative_to(data_root.resolve()) or not path.is_file():
            continue
        body = path.read_bytes()
        meta = FetchMetadata(
            http_status=row["http_status"],
            request_url=row["request_url"],
            final_url=row["request_url"],
            finished_at=row["producer_observed_at"],
            response_sha256=row["response_sha256"],
        )
        parsed = parse_goods(body, row["goods_id"], metadata=meta)
        p = parsed.payload
        if (
            p
            and p.seller_id == seller_id
            and p.shop_sales
            and p.shop_sales.precision == "exact"
            and p.fans.precision == "exact"
        ):
            result = MonitorResult(
                target_type="shop",
                target_id=seller_id,
                response_identity=seller_id,
                identity_source="response",
                status="success",
                payload=MonitorPayload(
                    name=p.shop_name, seller_id=seller_id, sales=p.shop_sales, fans=p.fans
                ),
                extract_source="http_structured",
                parser_version=parsed.parser_version,
                fetch_metadata=meta,
            )
            return body, result
    return None


def cover_url(conn, goods_id, data_root):
    """Recover a cover URL from saved evidence without another product visit."""
    obs = OBS['goods']
    row = conn.execute(select(obs, evidence_files.c.relative_path).join(evidence_files, obs.c.evidence_ref == evidence_files.c.id).where(obs.c.goods_id == goods_id, obs.c.origin == 'native_monitor', obs.c.fetch_status.in_(['success', 'partial_success'])).order_by(obs.c.observed_at.desc()).limit(1)).mappings().first()
    if row:
        path = (data_root / row['relative_path']).resolve()
        if path.is_relative_to(data_root.resolve()) and path.is_file():
            result = parse_goods(path.read_bytes(), goods_id)
            return result.payload.cover_url if result.payload else None
    return None
