"""Small durable calculation receipts on the existing audit table and Worker."""
import json

from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import operation_audits as audits
from xhs_platform.monitoring.metrics import recalculate
from xhs_platform.monitoring.versions import active_version
from xhs_platform.workbench.history_package import encoded

REGISTERED='monitor_growth_registered'
COMPLETED='monitor_growth_completed'
FAILED='monitor_growth_failed'
CURSOR_OVERLAP=50


def _cursor_path(root):
    return (Path(root)/'monitor'/'growth-cursor.json') if root is not None else None


def _read_cursor(path):
    if path is None or not path.exists():
        return 0
    try:
        return max(0,int(json.loads(path.read_text(encoding='utf-8')).get('last_id',0) or 0))
    except Exception:
        return 0


def _write_cursor(path,last_id):
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'last_id':int(last_id)}),encoding='utf-8')
        tmp.replace(path)
    except Exception:
        pass


def event(conn,operation,key,data,kind):
    conn.execute(insert(audits).values(operation_type=operation,actor_type='system',
        target_type=kind,target_ref=key,summary=encoded(data),affected_rows=1,result='success' if operation!=FAILED else 'failed'))


def register(conn,kind,platform_id,observation_id,*,root=None,version=None):
    version=version or active_version(root)
    key=f'{kind}:{observation_id}:{version}'
    if not conn.scalar(select(audits.c.id).where(audits.c.operation_type==REGISTERED,audits.c.target_ref==key).limit(1)):
        event(conn,REGISTERED,key,{'kind':kind,'platform_id':platform_id,'observation_id':observation_id,'version':version},kind)
    return key


def process_pending(engine,root=None,*,limit=100,reference=None,full_scan=False):
    done=audits.alias('growth_done')
    condition=~select(done.c.id).where(done.c.operation_type==COMPLETED,done.c.target_ref==audits.c.target_ref).exists()
    use_cursor=reference is None and not full_scan and root is not None
    cpath=_cursor_path(root) if use_cursor else None
    watermark=_read_cursor(cpath) if use_cursor else 0
    max_reg_id=None
    query=select(audits.c.id,audits.c.target_ref,audits.c.summary).where(audits.c.operation_type==REGISTERED,condition).order_by(audits.c.id).limit(limit)
    if reference:
        query=query.where(audits.c.target_ref.startswith(f'{reference[0]}:{reference[1]}:'))
    with engine.connect() as conn:
        if use_cursor:
            max_reg_id=conn.scalar(select(func.max(audits.c.id)).where(audits.c.operation_type==REGISTERED))
            if watermark>0:
                query=query.where(audits.c.id>watermark)
        pending=list(conn.execute(query).mappings())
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
    if use_cursor and max_reg_id is not None:
        if not pending or (counts['failed']==0 and len(pending)<limit):
            next_wm=max(watermark,int(max_reg_id)-CURSOR_OVERLAP)
            if next_wm>watermark:
                _write_cursor(cpath,next_wm)
        elif pending:
            next_wm=max(watermark,int(pending[0]['id'])-1)
            if next_wm>watermark:
                _write_cursor(cpath,next_wm)
    return counts
