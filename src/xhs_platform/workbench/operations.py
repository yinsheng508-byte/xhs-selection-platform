"""Operator-only counts and bounded attribution; never expose credentials or file bodies."""
from datetime import UTC,datetime
from sqlalchemy import Text,cast,func,select
from xhs_platform.db.catalog_schema import goods,shops,operation_audits
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.targets import TABLES,KEYS
from xhs_platform.monitoring.reconciliation import cohort_report
from xhs_platform.monitoring.quality import metric_quality
from xhs_platform.display.service import resolve
from .schema import catalog_visibility
from .visibility import _single_shared_ids


def inventory(conn,kind):
    entity,key,target=(goods if kind=='goods' else shops),KEYS[kind],TABLES[kind]
    eligible=select(catalog_visibility.c.platform_id,catalog_visibility.c.status).where(catalog_visibility.c.target_type==kind).subquery()
    displayed=entity.c[key].in_(_single_shared_ids(kind))
    state=func.coalesce(target.c.status,'not_monitored')
    visibility=__import__('sqlalchemy').case((displayed,'shared'),else_=func.coalesce(eligible.c.status,'private'))
    query=select(visibility.label('visibility'),state.label('monitor_state'),func.count().label('count')).select_from(entity).outerjoin(target,target.c[key]==entity.c[key]).outerjoin(eligible,eligible.c.platform_id==entity.c[key]).where(entity.c.deleted_at.is_(None)).group_by(visibility,state)
    rows=[dict(r) for r in conn.execute(query).mappings()]
    from xhs_platform.display.schema import items
    from .visibility import edition_allowed
    edition=resolve(conn)
    published=conn.scalar(select(func.count()).select_from(items).where(items.c.dataset_id==edition['id'],items.c.target_type==kind,edition_allowed(kind,items.c.platform_id))) if edition else 0
    eligible=sum(r['count'] for r in rows if r['visibility']=='shared' and r['monitor_state']!='removed')
    return {'unit':'objects','catalog':sum(r['count'] for r in rows),'groups':rows,'published':published,'pending_edition':max(0,eligible-published)}


def snapshot(conn):
    row=resolve(conn)
    requests=dict(conn.execute(select(operation_audits.c.operation_type,func.sum(operation_audits.c.affected_rows)).where(
        operation_audits.c.operation_type.in_(('monitor_http_dispatched','monitor_http_response','monitor_target_request_reserved')),
        operation_audits.c.created_at>=func.now()-__import__('datetime').timedelta(hours=24)).group_by(operation_audits.c.operation_type)).all())
    return {'state_as_of':datetime.now(UTC),'inventory':{k:inventory(conn,k) for k in TABLES},
        'cohorts':{k:cohort_report(conn,k) for k in TABLES},'quality':{k:metric_quality(conn,k) for k in TABLES},
        'request_events_24h':requests,'published':None if not row else {k:str(row[k]) for k in ('id','cutoff','published_at','calculation_version')},
        'schema':conn.scalar(__import__('sqlalchemy').text('SELECT version_num FROM alembic_version')),
        'database_bytes':conn.scalar(select(func.pg_database_size(func.current_database())))}


def trace(conn,kind,pid):
    obs=OBS[kind]
    columns=['id','task_id','shard_id','attempt_id','observation_key','producer_observed_at','received_at','fetch_status','error_code','evidence_ref','origin']
    samples=[{k:str(v) if v is not None else None for k,v in dict(r).items()} for r in conn.execute(select(*(obs.c[k] for k in columns)).where(obs.c[KEYS[kind]]==pid).order_by(obs.c.id.desc()).limit(20)).mappings()]
    from xhs_platform.monitoring.schema import growth_metrics
    metrics=[{k:str(v) if v is not None else None for k,v in dict(r).items()} for r in conn.execute(select(growth_metrics.c.current_observation_id,growth_metrics.c.calculation_version,growth_metrics.c.ineligible_reason,growth_metrics.c.estimated_24h_growth).where(growth_metrics.c.target_type==kind,growth_metrics.c.target_platform_id==pid).order_by(growth_metrics.c.id.desc()).limit(20)).mappings()]
    from xhs_platform.display.schema import items,datasets
    editions=[dict(r) for r in conn.execute(select(cast(datasets.c.id,Text).label('dataset_id'),datasets.c.state,datasets.c.published_at).join(items,items.c.dataset_id==datasets.c.id).where(items.c.target_type==kind,items.c.platform_id==pid).order_by(datasets.c.cutoff.desc()).limit(5)).mappings()]
    return {'platform_id':pid,'target_type':kind,'stage':'audit','state_as_of':datetime.now(UTC),'samples':samples,'metrics':metrics,'editions':editions}
