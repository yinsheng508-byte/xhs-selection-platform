"""Small replay summaries and evidence holds on the existing operation audit log."""
import json
from datetime import UTC,datetime,timedelta
from sqlalchemy import select,insert,text
from xhs_platform.db.catalog_schema import operation_audits as audits

ANOMALIES={'SALES_DECREASE','SAMPLING_TIME_CONFLICT','SOURCE_CHANGED','SOURCE_UNCALIBRATED'}
PROTECT='monitor_anomaly_evidence'
REPLAY='monitor_metric_anomaly'


def _append(conn,operation,key,data,kind):
    conn.execute(insert(audits).values(operation_type=operation,actor_type='system',target_type=kind,
        target_ref=key,summary=json.dumps(data,default=str,sort_keys=True),affected_rows=1,result='success'))


def protect_inputs(conn,kind,platform_id,metric_id,version,reason,summaries,*,now=None):
    key=f'{kind}:{metric_id}:{version}'
    if conn.scalar(select(audits.c.id).where(audits.c.operation_type==REPLAY,audits.c.target_ref==key).limit(1)):return
    now=now or datetime.now(UTC)
    # Metadata can outlive bytes. Never claim body presence based on a UUID alone.
    data={'kind':kind,'platform_id':platform_id,'reason':reason,'version':version,'metric_id':metric_id,
          'inputs':summaries,'replay_level':'references_and_summary' if any(r.get('evidence_ref') for r in summaries) else 'summary_only',
          'body_presence':'requires_manifest_verification','resolved':False,'retain_until':(now+timedelta(days=30)).isoformat()}
    _append(conn,REPLAY,key,data,kind)
    for identity in sorted({str(r['evidence_ref']) for r in summaries if r.get('evidence_ref')}):
        conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':'daily-expiry:'+identity})
        _append(conn,PROTECT,identity,{'event':key,'resolved':False,'retain_until':data['retain_until']},'evidence')


def protected(conn,identity,now):
    rows=list(conn.scalars(select(audits.c.summary).where(audits.c.operation_type==PROTECT,
        audits.c.target_ref==str(identity)).order_by(audits.c.id.desc())))
    latest={}
    for raw in rows:
        row=json.loads(raw);latest.setdefault(row['event'],row)
    return any(not r['resolved'] or datetime.fromisoformat(r['retain_until'])>now for r in latest.values())


def protected_ids(conn,now):
    """Load only anomaly hold receipts once, so held files don't starve expiry batches."""
    latest={}
    for identity,raw in conn.execute(select(audits.c.target_ref,audits.c.summary).where(
            audits.c.operation_type==PROTECT).order_by(audits.c.id.desc())):
        row=json.loads(raw);latest.setdefault((identity,row['event']),row)
    return {identity for (identity,event),r in latest.items()
            if not r['resolved'] or datetime.fromisoformat(r['retain_until'])>now}


def resolve_evidence(conn,identity,event,*,now=None):
    """Resolution retains the original minimum thirty-day period and other open events."""
    rows=list(conn.scalars(select(audits.c.summary).where(audits.c.operation_type==PROTECT,
        audits.c.target_ref==str(identity)).order_by(audits.c.id.desc())))
    row=next((json.loads(raw) for raw in rows if json.loads(raw)['event']==event),None)
    if row is None:return False
    _append(conn,PROTECT,str(identity),dict(row,resolved=True,resolved_at=(now or datetime.now(UTC)).isoformat()),'evidence')
    return True
