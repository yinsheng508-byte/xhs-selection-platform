"""Display eligibility is independent of collection and personal membership."""
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.workbench.schema import catalog_visibility


def share(conn, kind, platform_id, *, reason="explicit enrollment"):
    state = conn.scalar(select(catalog_visibility.c.status).where(
        catalog_visibility.c.target_type == kind,
        catalog_visibility.c.platform_id == platform_id))
    if state == "withdrawn":
        raise CoreError("MONITOR_MANAGED_BY_OPERATOR", "conflict", message="该资料已撤回，请联系运营")
    conn.execute(insert(catalog_visibility).values(target_type=kind, platform_id=platform_id,
        status="shared", reason=reason).on_conflict_do_update(
            index_elements=["target_type","platform_id"],
            set_={"status":"shared","reason":reason,"updated_at":func.clock_timestamp()},
            where=catalog_visibility.c.status=="pending"))


def withdraw(conn, kind, platform_id):
    if conn.scalar(select(catalog_visibility.c.status).where(catalog_visibility.c.target_type==kind,catalog_visibility.c.platform_id==platform_id))=="withdrawn":return
    from .visibility import _single_shared_ids
    shared=_single_shared_ids(kind).subquery()
    was_shared=conn.scalar(select(shared.c[0]).where(shared.c[0]==platform_id).limit(1)) is not None
    reason='operator remove' if was_shared else 'operator remove private'
    conn.execute(insert(catalog_visibility).values(target_type=kind, platform_id=platform_id,
        status="withdrawn", reason=reason).on_conflict_do_update(
            index_elements=["target_type", "platform_id"],
            set_={"status": "withdrawn", "reason": reason, "updated_at": func.clock_timestamp()}))
