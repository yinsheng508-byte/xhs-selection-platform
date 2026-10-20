"""Small durable calculation receipts on the existing audit table and Worker."""
import json

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import operation_audits as audits
from xhs_platform.monitoring.metrics import recalculate
from xhs_platform.monitoring.versions import active_version
from xhs_platform.workbench.history_package import encoded

REGISTERED='monitor_growth_registered'
COMPLETED='monitor_growth_completed'
FAILED='monitor_growth_failed'


def event(conn,operation,key,data,kind):
    conn.execute(insert(audits).values(operation_type=operation,actor_type='system',
        target_type=kind,target_ref=key,summary=encoded(data),affected_rows=1,result='success' if operation!=FAILED else 'failed'))


def register(conn,kind,platform_id,observation_id,*,root=None,version=None):
    version=version or active_version(root)
    key=f'{kind}:{observation_id}:{version}'
    if not conn.scalar(select(audits.c.id).where(audits.c.operation_type==REGISTERED,audits.c.target_ref==key).limit(1)):
        event(conn,REGISTERED,key,{'kind':kind,'platform_id':platform_id,'observation_id':observation_id,'version':version},kind)
    return key


def process_pending(engine,root=None,*,limit=100,reference=None):
    done=audits.alias('growth_done')
    condition=~select(done.c.id).where(done.c.operation_type==COMPLETED,done.c.target_ref==audits.c.target_ref).exists()
    query=select(audits.c.target_ref,audits.c.summary).where(audits.c.operation_type==REGISTERED,condition).order_by(audits.c.id).limit(limit)
    if reference:query=query.where(audits.c.target_ref.startswith(f'{reference[0]}:{reference[1]}:'))
    with engine.connect() as conn:pending=list(conn.execute(query).mappings())
    counts={'processed':0,'failed':0}
    for item in pending:
        data=json.loads(item['summary']);kind=data['kind'];key=item['target_ref']
        try:
            with engine.begin() as conn:
                from sqlalchemy import text
                conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':key})
                if conn.scalar(select(audits.c.id).where(audits.c.operation_type==COMPLETED,audits.c.target_ref==key).limit(1)):continue
                selected=active_version(root)
                if selected!=data['version']:
                    register(conn,kind,data['platform_id'],data['observation_id'],version=selected)
                    event(conn,COMPLETED,key,{'status':'superseded','replacement_version':selected},kind)
                    continue
                result=recalculate(conn,kind,data['platform_id'],current_id=data['observation_id'],version=data['version'])
                if result.get('current_observation_id') is None:raise CoreError('GROWTH_SAMPLE_MISSING','conflict')
                event(conn,COMPLETED,key,{'status':result['status'],'metric_id':result['metric_id'],'reason':result['ineligible_reason']},kind)
            counts['processed']+=1
        except Exception as exc:
            # The sample was committed before this transaction. No fetch is retried.
            code=exc.error.code if isinstance(exc,CoreError) else type(exc).__name__
            with engine.begin() as conn:event(conn,FAILED,key,{'code':code},kind)
            counts['failed']+=1
    return counts
