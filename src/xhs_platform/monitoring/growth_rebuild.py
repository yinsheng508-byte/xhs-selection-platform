"""Explicit versioned history rebuild; original samples and old metrics stay intact."""
import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select, text, cast, Text

from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import operation_audits
from xhs_platform.monitoring.metrics import (
    KEYS,
    TABLES,
    append_metric,
    logical_key,
    sample_time,
    web_sample,
)
from xhs_platform.monitoring.versions import activate
from xhs_platform.workbench.history_package import checksum


def checkpoint(conn):
    return {k:list(conn.execute(select(func.count(),func.max(t.c.id))).one()) for k,t in TABLES.items()}


def _save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.'+uuid4().hex+'.tmp');temp.write_text(json.dumps(value,default=str,ensure_ascii=False,sort_keys=True));temp.replace(path)


def rebuild(engine,root,run_id,*,switch=False,policy='v2'):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',run_id):raise CoreError('INVALID_RUN_ID','validation')
    if policy not in ('v2','v3'):raise CoreError('GROWTH_POLICY_MISMATCH','validation')
    version='monitor-growth-'+policy+'-'+run_id;root=Path(root)
    snapshots={}
    with engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn,conn.begin():
        conn.execute(text('SET TRANSACTION READ ONLY'))
        resolutions=operation_audits.alias('conflict_resolutions')
        resolved=select(resolutions.c.id).where(resolutions.c.operation_type=='history_conflict_resolution',resolutions.c.target_ref==cast(operation_audits.c.id,Text)).exists()
        if conn.scalar(select(operation_audits.c.id).where(operation_audits.c.operation_type=='history_conflict',~resolved).limit(1)):
            raise CoreError('HISTORY_CONFLICT_UNRESOLVED','conflict')
        before=checkpoint(conn)
        cutoff=conn.scalar(select(func.now()))
        for kind,table in TABLES.items():
            query=select(table)
            if policy=='v3':
                from .targets import TABLES as TARGETS
                from xhs_platform.display.schema import items,datasets
                from sqlalchemy import union
                target=TARGETS[kind]
                scope=union(select(target.c[KEYS[kind]]).where(target.c.status=='active'),
                    select(items.c.platform_id).join(datasets,items.c.dataset_id==datasets.c.id).where(
                        datasets.c.state=='published',items.c.target_type==kind))
                query=query.where(table.c[KEYS[kind]].in_(scope),table.c.producer_observed_at<=cutoff)
            snapshots[kind]=[dict(r) for r in conn.execute(query.order_by(table.c[KEYS[kind]],table.c.producer_observed_at,table.c.id)).mappings()]
    identity={kind:checksum([{k:(sample_time(r).astimezone(UTC).isoformat() if k=='producer_observed_at' else r.get(k)) for k in ('id',KEYS[kind],'observation_key','payload_digest','producer_observed_at','sales_value','sales_precision','parser_version','normalization_version','fetch_status','origin','source_context')} for r in values]) for kind,values in snapshots.items()}
    input_digest=checksum(identity)
    path=root/'monitor/metric-versions'/(version+'.json')
    if path.exists():
        existing=json.loads(path.read_text())
        if existing['input_digest']!=input_digest:raise CoreError('GROWTH_INPUT_CHANGED','conflict')
        if existing['status']=='complete':
            if switch:activate(root,version,{'input_digest':input_digest,'activated_at':datetime.now(UTC).isoformat()})
            return {**existing,'activated':switch,'reused':True}
    result={'version':version,'input_digest':input_digest,'checkpoint':before,'status':'building','targets':{},'created_at':datetime.now(UTC).isoformat()}
    _save(path,result)
    for kind,values in snapshots.items():
        groups=defaultdict(list)
        for row in values:
            if policy=='v3' or row['fetch_status'] in ('success','partial_success') and row['sales_value'] is not None:
                groups[row[KEYS[kind]]].append(row)
        reasons=Counter();completed=0
        with engine.connect() as conn:
            for pid,observations in groups.items():
                at_values=defaultdict(set)
                for row in observations:at_values[sample_time(row)].add(row['sales_value'])
                for index,current in enumerate(observations):
                    if current['fetch_status'] not in ('success','partial_success') or current['sales_value'] is None:continue
                    if not web_sample(current):continue
                    if policy=='v3' and (current['origin']!='native_monitor' or sample_time(current)<cutoff-timedelta(days=30)):continue
                    current['_time_conflict']=len(at_values[sample_time(current)])>1
                    previous=next((r for r in reversed(observations[:index]) if logical_key(r)!=logical_key(current)),None)
                    if previous and len(at_values[sample_time(previous)])>1:current['_time_conflict']=True
                    if policy=='v3':
                        from .policy_v3 import prepare
                        current.pop('_time_conflict',None)
                        values,context,previous=prepare(kind,current,observations)
                        current['_v3_values']=values;current['_v3_context']=context
                    calculated=append_metric(conn,kind,pid,current,previous,version=version)
                    reasons[calculated['ineligible_reason'] or 'eligible']+=1;completed+=1
                    if completed%500==0:conn.commit()
            conn.commit()
            result['targets'][kind]={'objects':len(groups),'anchors':completed,'reasons':dict(reasons)}
    with engine.connect() as conn:
        if checkpoint(conn)!=before:raise CoreError('GROWTH_SOURCE_MOVED','conflict',message='源记录已增加，保留候选指标并用新批次重算后再切换')
    result.update(status='complete',completed_at=datetime.now(UTC).isoformat())
    _save(path,result)
    if switch:activate(root,version,{'input_digest':input_digest,'activated_at':datetime.now(UTC).isoformat()})
    result['activated']=switch
    return result
