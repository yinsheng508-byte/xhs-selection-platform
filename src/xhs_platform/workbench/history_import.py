"""Bounded append-only history import into the existing business tables."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zipfile import ZipFile

from sqlalchemy import DateTime, Numeric, select, text, update, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.categories.schema import goods_categories, product_categories
from xhs_platform.contracts.core import CoreError
from xhs_platform.db.catalog_schema import (
    collection_observations,
    evidence_files,
    goods,
    keywords,
    operation_audits,
    shops,
    source_hits,
)
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.schema import goods_images
from xhs_platform.monitoring.targets import KEYS
from xhs_platform.workbench.history_package import (
    ORDER,
    checksum,
    encoded,
    inspect_package,
    safe_path,
)

RAW_CORE = ('entity_type','entity_platform_id','observed_at','producer_observed_at',
            'fields_json','raw_text_json','precision_json','field_status_json',
            'collector_type','parser_version','normalization_version')
TABLES = {t.name: t for t in (shops,goods,keywords,product_categories,goods_categories,
                             evidence_files,source_hits,collection_observations,goods_images)}
TABLES.update({t.name:t for t in OBS.values()})


def receipt(conn, operation, target, data, actor='history-import'):
    conn.execute(insert(operation_audits).values(operation_type=operation, actor_type='operator',
        actor_id=str(actor), target_type='history', target_ref=target, summary=encoded(data),
        affected_rows=data.get('inserted',0), result='success'))


def rows(package, name):
    if f'tables/{name}.jsonl' not in package.namelist(): return
    with package.open(f'tables/{name}.jsonl') as file:
        for line in file: yield json.loads(line)


def coerce(table, value):
    result={}
    for key,value in value.items():
        if key not in table.c: continue
        column=table.c[key]
        if value is not None:
            if isinstance(column.type, DateTime) and isinstance(value,str): value=datetime.fromisoformat(value)
            elif isinstance(column.type, PGUUID) and isinstance(value,str): value=UUID(value)
            elif isinstance(column.type, Numeric): value=Decimal(str(value))
        result[key]=value
    return result


def amount(value):
    try:
        n=Decimal(str(value))
        return int(n) if n.is_finite() and n == n.to_integral_value() and 0 <= n <= 9223372036854775807 else None
    except (ValueError,InvalidOperation): return None


def norm_key(kind, key):
    return 'history-'+checksum([kind,key])


def raw_signature(row):
    """Compare instants, not database session timezone renderings."""
    values={k:json.loads(encoded(row.get(k))) for k in RAW_CORE}
    for key in ('observed_at','producer_observed_at'):
        if values[key] is not None:
            at=datetime.fromisoformat(str(values[key]))
            if at.tzinfo is None:raise CoreError('HISTORY_TIMEZONE_MISSING','validation')
            values[key]=at.astimezone(UTC).isoformat()
    return checksum(values)


def _append_normalized(conn, row, manifest, kind, *, raw=True):
    table=OBS[kind]; platform=row['entity_platform_id'] if raw else row[KEYS[kind]]
    original_key=row['observation_key']
    # An original C2 row already present in the target remains native and untouched.
    existing=conn.execute(select(table).where(table.c.observation_key==original_key)).mappings().first()
    if existing and not raw:
        if existing['payload_digest'] != row['payload_digest']:
            receipt(conn,'history_conflict',norm_key(kind,original_key),{'original_row':row,'source_name':manifest['source_name'],'reason':'native_key_payload_conflict'})
            return {'normalized_conflict':1}
        return {'normalized_existing':1}
    fields=row.get('fields_json',{}) if raw else {}
    precision=row.get('precision_json',{}).get('sales','missing') if raw else row['sales_precision']
    value=amount(fields.get('sales') if raw else row.get('sales_value'))
    observed=row.get('producer_observed_at')
    if not observed or (raw and (value is None or precision not in ('exact','approximate'))):
        return {'raw_only':1}
    if not raw and value is None: precision='missing'
    source=row['collector_type'] if raw else row['extract_source']
    web=source in ('http_structured','shop_ssr')
    identity={'key':original_key,'kind':kind,'platform_id':platform,'at':datetime.fromisoformat(str(observed)).astimezone(UTC).isoformat(),
              'sales':value,'precision':precision,'source':source,'status':'success' if raw else row['fetch_status'],
              'parser':row['parser_version'],'normalizer':row['normalization_version']}
    context={'source_name':manifest['source_name'],'original_key':original_key,
             'source_payload_digest':row.get('payload_digest'),'batch_id':manifest['batch_id'],
             'web_verified':web,'sampling_role':'web' if web else 'mobile',
             'original_refs':{k:row.get(k) for k in ('id','task_id','shard_id','attempt_id','evidence_ref')},
             'identity_digest':checksum(identity)}
    payload={'observation_key':norm_key(kind,original_key),'payload_digest':checksum(identity),
             KEYS[kind]:platform,'observed_at':row['observed_at'],
             'producer_observed_at':observed,'received_at':row.get('received_at') or row['observed_at'],
             'sales_value':value,'sales_text':row.get('raw_text_json',{}).get('sales') if raw else row.get('sales_text'),
             'sales_precision':precision,'parser_version':row['parser_version'],
             'normalization_version':row['normalization_version'],'extract_source':source,
             'fetch_status':'success' if raw else row['fetch_status'],
             'origin':'historical_import','source_context':context,'task_id':None,'shard_id':None,'attempt_id':None}
    if not raw:
        for key in ('http_status','request_url','response_sha256','content_type','elapsed_ms','error_code','error_message'):
            payload[key]=row.get(key)
    if kind=='goods':
        payload['seller_id']=fields.get('seller_id') if raw else row.get('seller_id')
        if not raw:
            payload['price_value']=row.get('price_value');payload['price_text']=row.get('price_text')
    elif not raw:payload['fans_value']=row.get('fans_value')
    if not raw and row.get('evidence_ref'):
        payload['evidence_ref']=uuid5(NAMESPACE_URL,manifest['source_name']+':evidence:'+str(row['evidence_ref']))
    old=conn.execute(select(table).where(table.c.observation_key==payload['observation_key'])).mappings().first()
    if old:
        candidate=coerce(table,payload)
        same=all(old[k]==v for k,v in candidate.items() if k not in {'payload_digest','source_context','received_at'})
        if old['payload_digest']==payload['payload_digest'] or same:return {'normalized_existing':1}
        receipt(conn,'history_conflict',norm_key(kind,original_key),{'original_row':row,'source_name':manifest['source_name'],'reason':'normalized_key_payload_conflict'})
        return {'normalized_conflict':1}
    conn.execute(insert(table).values(**coerce(table,payload)))
    return {'normalized_inserted':1}


def _null_fill(conn, table, row, key, counter):
    value=coerce(table,{k:v for k,v in row.items() if k!='id'})
    old=conn.execute(select(table).where(table.c[key]==value[key])).mappings().first()
    if old is None:
        conn.execute(insert(table).values(**value));counter['inserted']+=1
    else:
        counter['existing']+=1
        # first/last seen, ownership, state, and nonempty values are never rewritten.
        allowed={'title','name','goods_url','shop_url','seller_id','current_price','price_text',
                 'current_sales','sales_text','sales_precision','current_fans'}
        fill={k:v for k,v in value.items() if k in allowed and old[k] is None and v is not None}
        if fill:
            conn.execute(update(table).where(table.c[key]==value[key]).values(**fill))
            receipt(conn,'history_null_fill',str(value[key]),{'fields':fill})
            counter['filled_fields']+=len(fill)


def _process(conn,name,group,manifest,mappings,actor):
    table=TABLES[name]; counter=Counter()
    for original in group:
        row=dict(original)
        if name in ('goods','shops'):
            _null_fill(conn,table,row,'goods_id' if name=='goods' else 'seller_id',counter)
            # A history package is an upload batch, never an enrollment action.
            kind='goods' if name=='goods' else 'shop'; pid=row[KEYS[kind]]
            conn.execute(insert(source_hits).values(hit_key=checksum(['history-upload',manifest['batch_id'],kind,pid]),
                entity_type=kind,entity_platform_id=pid,source_type='user_input',source_ref=manifest['batch_id'],
                hit_at=datetime.now(UTC),metadata_json={'input_kind':'history_package',
                'filename':manifest.get('filename',manifest['source_name']), 'source_name':manifest['source_name']}
            ).on_conflict_do_nothing(index_elements=['hit_key']))
        elif name=='keywords':
            row.pop('id',None)
            conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing(index_elements=['normalized_text']))
            counter['processed']+=1
        elif name=='product_categories':
            row['id']=mappings['categories'][str(row['id'])]
            conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing())
            counter['processed']+=1
        elif name=='goods_categories':
            row['category_id']=mappings['categories'][str(row['category_id'])]
            conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing())
            counter['processed']+=1
        elif name=='evidence_files':
            row['id']=uuid5(NAMESPACE_URL,manifest['source_name']+':evidence:'+str(row['id']))
            row['task_id']=None
            # References retain their existing path unless a bundled file was safely relocated.
            row['relative_path']=mappings['files'].get(row['relative_path'],row['relative_path'])
            conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing())
            counter['processed']+=1
        elif name=='source_hits':
            row.pop('id',None)
            row['task_id']=None
            row['keyword_id']=mappings['keywords'].get(row.get('keyword_id'))
            row['metadata_json']={**row['metadata_json'],'history_source':{'source_name':manifest['source_name'],
                'original_task_id':original.get('task_id'),'original_keyword_id':original.get('keyword_id')}}
            conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing(index_elements=['hit_key']))
            counter['processed']+=1
        elif name=='collection_observations':
            signature=raw_signature(row)
            old=conn.execute(select(table).where(table.c.observation_key==row['observation_key'])).mappings().first()
            conflict=old is not None and raw_signature(old)!=signature
            if old is not None and not conflict:
                counter['existing']+=1
            else:
                if conflict:
                    row['observation_key']='history-conflict-'+checksum([manifest['source_name'],original['observation_key'],signature])
                    receipt(conn,'history_conflict',norm_key(row['entity_type'],original['observation_key']),
                            {'source_name':manifest['source_name'],'key':original['observation_key'],'signature':signature},actor)
                    counter['conflicts']+=1
                else:counter['inserted']+=1
                row.pop('id',None)
                for ref in ('task_id','shard_id','attempt_id','agent_id'):row[ref]=None
                if row.get('evidence_ref'):
                    row['evidence_ref']=uuid5(NAMESPACE_URL,manifest['source_name']+':evidence:'+str(row['evidence_ref']))
                row['capture_context']={**row.get('capture_context',{}),'history_source':{
                    'source_name':manifest['source_name'],'original_key':original['observation_key'],
                    'source_payload_digest':original['payload_digest'],'signature':signature,
                    'batch_id':manifest['batch_id'],'conflict':conflict,
                    'original_refs':{k:original.get(k) for k in ('id','task_id','shard_id','attempt_id','agent_id','evidence_ref')}}}
                conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing(index_elements=['observation_key']))
            if not conflict and row['entity_type'] in OBS:
                counter.update(_append_normalized(conn,original,manifest,row['entity_type']))
        elif name in ('goods_monitor_observations','shop_monitor_observations'):
            kind='goods' if name.startswith('goods') else 'shop'
            counter.update(_append_normalized(conn,original,manifest,kind,raw=False))
        elif name=='goods_images':
            row.pop('id',None)
            if row.get('local_path'):row['local_path']=mappings['files'].get(row['local_path'],row['local_path'])
            conn.execute(insert(table).values(**coerce(table,row)).on_conflict_do_nothing(index_elements=['goods_id','image_kind']))
            counter['processed']+=1
    return dict(counter)


def apply_package(engine,path,*,data_root,actor='operator',max_batches=None):
    manifest=inspect_package(path); batch=manifest['batch_id']; mappings={'keywords':{},'categories':{},'files':{}}
    root=Path(data_root).resolve(); root.mkdir(parents=True,exist_ok=True)
    with ZipFile(path) as package:
        for item in manifest['files']:
            if not item['bundled']: continue
            relative=safe_path(item['path'])
            prefix='monitored-images/imported' if relative.startswith('monitored-images/') else 'evidence/imported'
            target=f'{prefix}/{item["sha256"]}'; destination=root/target
            destination.parent.mkdir(parents=True,exist_ok=True)
            if not destination.exists():
                temp=destination.with_suffix('.'+uuid4().hex+'.tmp')
                with package.open('files/'+relative) as src,temp.open('wb') as dst:
                    for chunk in iter(lambda:src.read(1024*1024),b''):dst.write(chunk)
                temp.replace(destination)
            if hashlib.sha256(destination.read_bytes()).hexdigest()!=item['sha256']:
                raise CoreError('HISTORY_FILE_CONFLICT','validation')
            mappings['files'][relative]=target
        with engine.begin() as conn:
            for row in rows(package,'product_categories'):
                existing=conn.scalar(select(product_categories.c.id).where(product_categories.c.normalized_name==row['normalized_name']))
                candidate=UUID(row['id'])
                collision=conn.scalar(select(product_categories.c.normalized_name).where(product_categories.c.id==candidate))
                mappings['categories'][row['id']]=existing or (uuid5(NAMESPACE_URL,manifest['source_name']+':category:'+row['id']) if collision else candidate)
            keyword_rows=list(rows(package,'keywords'))
            if keyword_rows:
                normalized={r['normalized_text'] for r in keyword_rows}
                stored=dict(conn.execute(select(keywords.c.normalized_text,keywords.c.id).where(keywords.c.normalized_text.in_(normalized))).all())
                # Keywords are always processed before hits, and repeated application reuses their IDs.
                for row in keyword_rows:
                    if row['normalized_text'] not in stored:
                        value={k:v for k,v in row.items() if k!='id'}
                        stored[row['normalized_text']]=conn.scalar(insert(keywords).values(**coerce(keywords,value)).returning(keywords.c.id))
                    mappings['keywords'][row['id']]=stored[row['normalized_text']]
            done=set(conn.scalars(select(operation_audits.c.target_ref).where(operation_audits.c.operation_type=='history_chunk')))
        processed=0
        for name in ORDER:
            if name not in manifest['tables']:continue
            group=[];offset=0
            for row in rows(package,name):
                group.append(row)
                if len(group)==500:
                    key=f'{batch}:{name}:{offset}'
                    if key not in done:
                        with engine.begin() as conn:
                            conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':'history:'+batch})
                            exists=conn.scalar(select(operation_audits.c.id).where(operation_audits.c.operation_type=='history_chunk',operation_audits.c.target_ref==key).limit(1))
                            if not exists:
                                result=_process(conn,name,group,manifest,mappings,actor)
                                receipt(conn,'history_chunk',key,{'table':name,'offset':offset,'rows':len(group),**result},actor)
                        processed+=1
                    offset+=len(group);group=[]
                    if max_batches and processed>=max_batches:return _finish(engine,batch,manifest,root)
            if group:
                key=f'{batch}:{name}:{offset}'
                if key not in done:
                    with engine.begin() as conn:
                        conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':'history:'+batch})
                        exists=conn.scalar(select(operation_audits.c.id).where(operation_audits.c.operation_type=='history_chunk',operation_audits.c.target_ref==key).limit(1))
                        if not exists:
                            result=_process(conn,name,group,manifest,mappings,actor)
                            receipt(conn,'history_chunk',key,{'table':name,'offset':offset,'rows':len(group),**result},actor)
                    processed+=1
                if max_batches and processed>=max_batches:return _finish(engine,batch,manifest,root)
    return _finish(engine,batch,manifest,root)


def package_status(engine,batch,manifest=None):
    with engine.connect() as conn:
        receipts=list(conn.scalars(select(operation_audits.c.summary).where(
            operation_audits.c.operation_type=='history_chunk',operation_audits.c.target_ref.startswith(batch+':'))))
        file_result=conn.scalar(select(operation_audits.c.summary).where(operation_audits.c.operation_type=='history_files_checked',operation_audits.c.target_ref==batch).order_by(operation_audits.c.id.desc()).limit(1))
    result={};done=Counter()
    for item in receipts:
        value=json.loads(item); name=value.pop('table');value.pop('offset')
        counters=result.setdefault(name,Counter());counters.update(value);done[name]+=value['rows']
    conflict_total=sum(v.get('conflicts',0)+v.get('normalized_conflict',0) for v in result.values())
    with engine.connect() as conn:
        resolved=conn.scalar(select(func.coalesce(func.sum(operation_audits.c.affected_rows),0)).where(operation_audits.c.operation_type=='history_batch_resolution',operation_audits.c.target_ref==batch))
        adjustments=list(conn.scalars(select(operation_audits.c.summary).where(operation_audits.c.operation_type=='history_counter_adjustment',operation_audits.c.target_ref==batch)))
    for adjustment in adjustments:
        for name,counters in json.loads(adjustment)['tables'].items():result.setdefault(name,Counter()).update(counters)
    complete=bool(manifest) and all(done[k]==v['count'] for k,v in manifest['tables'].items())
    return {'batch_id':batch,'complete':complete,'tables':result,
            'files':json.loads(file_result) if file_result else None,
            'conflicts':max(0,conflict_total-resolved)}


def _finish(engine,batch,manifest,root,*,recheck_files=False):
    status=package_status(engine,batch,manifest)
    if not status['complete']:return status
    with engine.begin() as conn:
        found=conn.scalar(select(operation_audits.c.summary).where(
            operation_audits.c.operation_type=='history_files_checked',operation_audits.c.target_ref==batch).order_by(operation_audits.c.id.desc()).limit(1))
        if found and not recheck_files:status['files']=json.loads(found);return status
        files={'expected':len(manifest['files']),'available':0,'missing':0,'mismatch':0,'missing_paths':[]}
        for item in manifest['files']:
            relative=safe_path(item['path'])
            if item['bundled']:
                prefix='monitored-images/imported' if relative.startswith('monitored-images/') else 'evidence/imported'
                relative=prefix+'/'+item['sha256']
            path=(root/relative).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                files['missing']+=1;files['missing_paths'].append(item['path'])
            elif hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:files['mismatch']+=1
            else:files['available']+=1
        receipt(conn,'history_files_checked',batch,files)
        status['files']=files
    return status
