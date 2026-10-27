"""Keep diagnostic request events seven days; preserve per-batch totals and facts."""
import json
from datetime import UTC,datetime,timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo
from sqlalchemy import delete,func,insert,select,text
from xhs_platform.db.catalog_schema import operation_audits as audits
TYPES=('monitor_http_dispatched','monitor_http_response','monitor_target_request_reserved')


def expire_request_logs(engine,*,access_state=None,limit=1000,now=None):
    if access_state and access_state.outcome():return {'status':'protected_by_collection_control','deleted':0}
    with engine.begin() as c:
        if not c.scalar(text('SELECT pg_try_advisory_xact_lock(hashtext(:key))'),{'key':'request-log-retention'}):return {'status':'busy','deleted':0}
        rows=list(c.execute(select(audits.c.id,audits.c.operation_type,audits.c.created_at).where(
            audits.c.operation_type.in_(TYPES),audits.c.created_at<(now or datetime.now(UTC))-timedelta(days=7))
            .order_by(audits.c.created_at,audits.c.id).limit(limit).with_for_update(skip_locked=True)).mappings())
        if not rows:return {'status':'current','deleted':0}
        counts={}
        for r in rows:
            key=r['created_at'].astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()+':'+r['operation_type'];counts[key]=counts.get(key,0)+1
        # Summary and removal commit together; today's reservations cannot be removed.
        c.execute(insert(audits).values(operation_type='monitor_request_log_summary',actor_type='system',target_type='request_log',
            target_ref=str(uuid4()),summary=json.dumps({'counts':counts,'first_id':rows[0]['id'],'last_id':rows[-1]['id'],'retention_days':7,'timezone':'Asia/Shanghai'}),
            affected_rows=len(rows),result='success'))
        c.execute(delete(audits).where(audits.c.id.in_([r['id'] for r in rows])))
        return {'status':'expired','deleted':len(rows)}
