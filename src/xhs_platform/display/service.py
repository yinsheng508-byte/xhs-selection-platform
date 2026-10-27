"""Freeze actual business inputs in one MVCC transaction, then publish atomically.

No clocks, MAX(id), or live references are used as a substitute for frozen values.
Daily trends contain the last valid sales and growth sample independently.
"""
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import Date, DateTime, Text, and_, cast, func, insert, literal, select, text, union_all, update
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.sql.sqltypes import JSON, NullType

from xhs_platform.db.catalog_schema import goods, shops
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.schema import goods_images
from xhs_platform.monitoring.targets import KEYS, TABLES
from xhs_platform.monitoring.versions import using_version
from xhs_platform.web_query.monitor_list import monitor_base
from xhs_platform.web_query.seven_day_sales import seven_day_sales
from xhs_platform.web_query.trend import point_select
from xhs_platform.workbench.visibility import _single_shared_ids
from .schema import datasets, items, HOT_COLUMNS, PROJECTION_FIELDS

LOCK='display-edition-build'
FORMAT_VERSION='edition-v2-quality'
WEEK=('seven_day_sales','seven_day_precision','seven_day_start','seven_day_end','seven_day_start_sales','seven_day_end_sales')


def json_row(relation):
    fields=[]
    for c in relation.c:
        # Numeric values are decimal strings before JSON encoding, never floats.
        value=c if isinstance(c.type, JSON) else cast(c,Text) if not isinstance(c.type, NullType) else cast(c,Text)
        if str(c.type)=='BOOLEAN' or isinstance(c.type,(Date,DateTime)): value=c
        fields.extend([cast(literal(c.name),Text),value])
    result=func.jsonb_build_object(*fields[:80])
    for start in range(80,len(fields),80):
        result=result.op('||')(func.jsonb_build_object(*fields[start:start+80]))
    return cast(result,__import__('sqlalchemy').dialects.postgresql.JSONB)


def frozen_rows(conn,kind):
    b=monitor_base(kind,True)
    weekly=seven_day_sales(conn,kind)
    o=OBS[kind];key=KEYS[kind]
    points=point_select(kind,None,display=True).where(o.c.producer_observed_at>=func.now()-timedelta(days=31),
        o.c.producer_observed_at<=func.now()).cte('frozen_points')
    day=cast(func.timezone('Asia/Shanghai',points.c.observed_at),Date)
    valid=points.c.fetch_status.in_(('success','partial_success')) & points.c.sales_value.is_not(None)
    # point_select also carries the platform identity for this bulk freeze.
    partition=[points.c.platform_id,day];order=[points.c.observed_at.desc(),points.c.id.desc()]
    sales=select(points.c.id,func.row_number().over(partition_by=partition,order_by=order).label('rn')).where(valid).subquery()
    growth=select(points.c.id,func.row_number().over(partition_by=partition,order_by=order).label('rn')).where(valid,points.c.estimated_24h_growth.is_not(None)).subquery()
    chosen=union_all(select(sales.c.id).where(sales.c.rn==1),select(growth.c.id).where(growth.c.rn==1))
    daily=select(points).where(points.c.id.in_(chosen)).subquery('compact_daily')
    trends=select(daily.c.platform_id,func.jsonb_agg(aggregate_order_by(json_row(daily),daily.c.observed_at,daily.c.id)).label('trend')).group_by(daily.c.platform_id).subquery()
    entity=goods if kind=='goods' else shops
    fields=[*b.c,*(weekly.c[name] for name in WEEK),func.coalesce(trends.c.trend,cast(literal('[]'),__import__('sqlalchemy').dialects.postgresql.JSONB)).label('trend')]
    query=select(*fields).outerjoin(weekly,weekly.c.platform_id==b.c.platform_id).outerjoin(trends,trends.c.platform_id==b.c.platform_id)
    if kind=='goods':
        query=query.add_columns(goods_images.c.local_path.label('cover_path'),goods_images.c.sha256.label('cover_sha256')).outerjoin(goods_images,and_(goods_images.c.goods_id==b.c.platform_id,goods_images.c.image_kind=='monitor_cover',goods_images.c.download_status=='saved'))
    # Current eligibility is frozen here; authorization is rechecked again on every GET.
    query=query.where(b.c.platform_id.in_(_single_shared_ids(kind)),b.c.monitor_status!='removed',
        b.c.platform_id.in_(select(entity.c[key]).where(entity.c.deleted_at.is_(None))))
    relation=query.subquery('frozen_business')
    return select(relation,json_row(relation).label('payload')).subquery('frozen_payload')


def freeze(engine,slot_key):
    with engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn,conn.begin(),using_version() as version:
        if not conn.scalar(text('SELECT pg_try_advisory_xact_lock(hashtext(:key))'),{'key':LOCK}):
            return {'status':'busy'}
        old=conn.execute(select(datasets).where(datasets.c.slot_key==slot_key)).mappings().first()
        if old:return {'status':old['state'],'dataset_id':str(old['parent_id'] if old['state']=='unchanged' else old['id'])}
        building=conn.execute(select(datasets).where(datasets.c.state=='building')).mappings().first()
        if building:return {'status':'building','dataset_id':str(building['id'])}
        parent=conn.execute(select(datasets).where(datasets.c.state=='published')).mappings().first()
        conn.execute(text('SET LOCAL jit=off'))
        conn.execute(text("SET LOCAL statement_timeout='180s'"))
        rows={kind:frozen_rows(conn,kind) for kind in ('goods','shop')}
        hashes=[];counts={};quality={}
        for kind,q in rows.items():
            digest,count,pending=conn.execute(select(func.md5(func.coalesce(func.string_agg(func.md5(cast(q.c.payload,Text)),aggregate_order_by(literal(''),q.c.platform_id)),'')),func.count(),func.count().filter(q.c.ineligible_reason=='CALCULATION_PENDING')).select_from(q)).one()
            hashes.append(digest);counts[kind]=count;quality[kind]={"calculation_pending":pending}
            if version.startswith('monitor-growth-v3'):
                current_valid,old,failed=conn.execute(select(
                    func.count().filter(q.c.metric_context['current_qualified'].astext=='true'),
                    func.count().filter((q.c.monitor_status=='active') & (func.coalesce(q.c.metric_context['current_qualified'].astext,'false')!='true')),
                    func.count().filter(q.c.ineligible_reason=='CALCULATION_FAILED')).select_from(q)).one()
                quality[kind].update(current_slot_valid=current_valid,not_updated=old,calculation_failed=failed)
        format_version='edition-v3-policy-20261022' if version.startswith('monitor-growth-v3') else FORMAT_VERSION
        fingerprint=hashlib.sha256(('|'.join([format_version,version,json.dumps(quality,sort_keys=True),*hashes])).encode()).hexdigest()
        id_=uuid4();at=conn.scalar(select(func.now()))
        unchanged=parent and parent['fingerprint']==fingerprint
        from xhs_platform.monitoring.reconciliation import cohort_report
        coverage={k:cohort_report(conn,k) for k in rows}
        partial=any(v['planned']>v['counts']['valid'] for v in coverage.values()) or any(v['calculation_pending'] or v.get('not_updated') or v.get('calculation_failed') for v in quality.values())
        report={'format_version':format_version,'counts':counts,'coverage':coverage,'quality':quality,'partial':partial,
            'input_frozen':True,'trend_granularity':'day'}
        conn.execute(insert(datasets).values(id=id_,slot_key=slot_key,state='unchanged' if unchanged else 'building',
            parent_id=parent['id'] if parent else None,cutoff=at,calculation_version=version,fingerprint=fingerprint,report=json.loads(json.dumps(report,default=str))))
        if unchanged:return {'status':'unchanged','dataset_id':str(parent['id'])}
        for kind,q in rows.items():
            values=[cast(q.c[c.name],c.type) if c.name in q.c else cast(literal(None),c.type) for c in HOT_COLUMNS]
            conn.execute(insert(items).from_select(['dataset_id','target_type','platform_id','payload',*(c.name for c in HOT_COLUMNS),'trend'],select(literal(id_),literal(kind),q.c.platform_id,q.c.payload.op('-')('trend'),*values,q.c.trend)))
        return {'status':'building','dataset_id':str(id_)}


def publish(engine,id_):
    with engine.begin() as conn:
        conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':LOCK})
        row=conn.execute(select(datasets).where(datasets.c.id==UUID(str(id_))).with_for_update()).mappings().one()
        if row['state']!='building':return {'status':row['state'],'dataset_id':str(row['id'])}
        active=conn.scalar(select(datasets.c.id).where(datasets.c.state=='published'))
        if active!=row['parent_id']:
            conn.execute(update(datasets).where(datasets.c.id==row['id']).values(state='failed'))
            return {'status':'stale_parent'}
        counts=dict(conn.execute(select(items.c.target_type,func.count()).where(items.c.dataset_id==row['id']).group_by(items.c.target_type)).all())
        if set(counts)-set(row['report']['counts']) or any(counts.get(k,0)!=v for k,v in row['report']['counts'].items()):raise ValueError('Frozen edition count mismatch')
        # Polymorphic sample identities cannot have one SQL FK. Validate them
        # before publishing, rather than treating broken references as missing data.
        for kind,obs in OBS.items():
            payload=items.c.payload;key=KEYS[kind]
            for field in ('current_observation_id','previous_observation_id'):
                reference=payload[field].astext
                valid=select(obs.c.id).where(obs.c.id==cast(reference,__import__('sqlalchemy').BigInteger),obs.c[key]==items.c.platform_id).exists()
                broken=conn.scalar(select(items.c.platform_id).where(items.c.dataset_id==row['id'],items.c.target_type==kind,
                    reference.is_not(None),~valid).limit(1))
                if broken:raise ValueError('Frozen sample attribution mismatch')
        from xhs_platform.workbench.overview import overview
        previous_info=dict(conn.info)
        try:
            conn.info['display_dataset']=dict(row)
            conn.info['include_collected']=True
            conn.info['workbench_visibility']={'single':True,'catalog':False,'primary':conn,
                'account':{'id':-1,'role':'operator'},'members':{},'bases':{}}
            cached=overview(conn)
            for name in ('personal','queried_at','dataset_id','data_cutoff','published_at','reference_day','stage','state_as_of','scope_changed','coverage','calculation_version'):cached.pop(name,None)
            report=dict(row['report'],overview=json.loads(json.dumps(cached,default=str)))
            conn.execute(update(datasets).where(datasets.c.id==row['id']).values(report=report))
        finally:
            conn.info.clear();conn.info.update(previous_info)
        if active:conn.execute(update(datasets).where(datasets.c.id==active).values(state='superseded'))
        conn.execute(update(datasets).where(datasets.c.id==row['id']).values(state='published',published_at=func.now()))
        return {'status':'published','dataset_id':str(row['id'])}


def build(engine,slot_key):
    result=freeze(engine,slot_key)
    if result['status']=='building':return publish(engine,result['dataset_id'])
    return result


def resolve(conn,requested=None):
    if requested:
        try:id_=UUID(str(requested))
        except ValueError:raise HTTPException(422,'Invalid dataset_id') from None
        row=conn.execute(select(datasets).where(datasets.c.id==id_)).mappings().first()
        if not row or row['state'] not in ('published','superseded'):
            raise HTTPException(410,detail={'code':'DATASET_EXPIRED','message':'此数据版已失效，请加载当前版'})
    else:
        row=conn.execute(select(datasets).where(datasets.c.state=='published')).mappings().first()
    return dict(row) if row else None


def metadata(conn):
    row=conn.info.get('display_dataset')
    if not row:return {}
    return {'dataset_id':str(row['id']),'data_cutoff':row['cutoff'],'published_at':row['published_at'],
        'reference_day':row['cutoff'].astimezone(ZoneInfo('Asia/Shanghai')).date(),
        'calculation_version':row['calculation_version'],'stage':'published','state_as_of':datetime.now(UTC),
        'scope_changed':scope_changed(conn,row),'coverage':row['report'].get('coverage',{}),
        'quality':row['report'].get('quality',{}),'partial':row['report'].get('partial',False)}


def scope_changed(conn,row):
    if 'display_scope_changed' not in conn.info:
        from xhs_platform.workbench.visibility import edition_allowed
        conn.info['display_scope_changed']=any(bool(conn.scalar(select(items.c.platform_id).where(
            items.c.dataset_id==row['id'],items.c.target_type==kind,~edition_allowed(kind,items.c.platform_id)).limit(1))) for kind in ('goods','shop'))
    return conn.info['display_scope_changed']


def projection(conn,kind):
    row=conn.info['display_dataset']
    return select(*(items.c[name] for name in PROJECTION_FIELDS[kind])).where(items.c.dataset_id==row['id'],items.c.target_type==kind).subquery('edition_business')


def weekly_projection(conn,kind):
    return select(items.c.platform_id,*(items.c[k] for k in WEEK)).where(items.c.dataset_id==conn.info['display_dataset']['id'],items.c.target_type==kind,items.c.seven_day_sales.is_not(None)).subquery('edition_weekly')



def rollback(engine,id_):
    from xhs_platform.db.catalog_schema import operation_audits
    with engine.begin() as c:
        c.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':LOCK})
        target=resolve(c,id_)
        current=resolve(c)
        if current['id']==target['id']:return {'status':'already_current','dataset_id':str(target['id'])}
        c.execute(update(datasets).where(datasets.c.id==current['id']).values(state='superseded'))
        c.execute(update(datasets).where(datasets.c.id==target['id']).values(state='published'))
        c.execute(insert(operation_audits).values(operation_type='display_pointer_rollback',actor_type='operator',
            target_type='dataset',target_ref=str(target['id']),summary=json.dumps({'previous':str(current['id'])}),affected_rows=1,result='success'))
        return {'status':'rolled_back','dataset_id':str(target['id'])}
