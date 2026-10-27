"""Immutable estimates from independent, attributable sales samples (>6 hours)."""
from datetime import timedelta, datetime, UTC
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from xhs_platform.contracts.core import CoreError
from xhs_platform.monitoring.schema import (
    goods_monitor_observations,
    growth_metrics,
    shop_monitor_observations,
)
from xhs_platform.monitoring.versions import DEFAULT_VERSION, active_version
from xhs_platform.workbench.history_package import checksum

VERSION=DEFAULT_VERSION
TABLES={'goods':goods_monitor_observations,'shop':shop_monitor_observations}
KEYS={'goods':'goods_id','shop':'seller_id'}


def _successful(table):
    return table.c.fetch_status.in_(('success','partial_success')) & table.c.sales_value.is_not(None)


def sample_time(row):return row.get('producer_observed_at') or row['observed_at']


def logical_key(row):return (row.get('source_context') or {}).get('original_key') or row['observation_key']


def web_sample(row):
    return row.get('origin','native_monitor')=='native_monitor' or (row.get('source_context') or {}).get('web_verified') is True


def pair(conn,kind,platform_id,*,current_id=None,version=None):
    if kind not in TABLES:raise CoreError('INVALID_PAYLOAD','validation')
    table=TABLES[kind]
    query=select(table).where(table.c[KEYS[kind]]==platform_id,_successful(table))
    if current_id is None:query=query.where(table.c.origin=='native_monitor')
    else:query=query.where(table.c.id==current_id)
    current=conn.execute(query.order_by(table.c.producer_observed_at.desc(),table.c.id.desc()).limit(1)).mappings().first()
    is_v3=(version or active_version()).split('-')[2]=='v3'
    if current is None or (not is_v3 and not web_sample(current)):return None,None
    current=dict(current);at=sample_time(current)
    if is_v3:
        from .policy_v3 import prepare
        history=list(conn.execute(select(table).where(table.c[KEYS[kind]]==platform_id,
            table.c.producer_observed_at<=at)).mappings())
        values,context,previous=prepare(kind,current,history)
        current['_v3_values']=values;current['_v3_context']=context
        return current,previous
    query=select(table).where(table.c[KEYS[kind]]==platform_id,_successful(table),
        table.c.id!=current['id'],table.c.producer_observed_at<=at,
        func.coalesce(table.c.source_context['original_key'].astext,table.c.observation_key)!=logical_key(current))
    previous=conn.execute(query.order_by(table.c.producer_observed_at.desc(),table.c.id.desc()).limit(1)).mappings().first()
    conflicting=conn.scalar(select(func.count(func.distinct(table.c.sales_value))).where(
        table.c[KEYS[kind]]==platform_id,_successful(table),table.c.producer_observed_at==at))
    current['_time_conflict']=conflicting>1
    if previous:
        previous_conflicts=conn.scalar(select(func.count(func.distinct(table.c.sales_value))).where(
            table.c[KEYS[kind]]==platform_id,_successful(table),table.c.producer_observed_at==sample_time(previous)))
        current['_time_conflict']=current['_time_conflict'] or previous_conflicts>1
    return current,dict(previous) if previous else None


def _approx_compatible(current,previous):
    if current['normalization_version']==previous['normalization_version'] and current['parser_version']==previous['parser_version']:
        return True
    # Validate the original token under the actual shared unit/plus conversion,
    # rather than relabeling either immutable source's normalization version.
    accepted={'numeric-v1','monitor-numeric-v1'}
    if {current['normalization_version'],previous['normalization_version']} - accepted:return False
    from xhs_platform.monitoring.parsers.normalization import normalize_count
    for row in (current,previous):
        metric,errors=normalize_count(row.get('sales_text'),'goods_cumulative_sales','$',exact_allowed=True)
        if errors or metric.precision!='approximate' or metric.value!=row['sales_value']:return False
    return True


def evaluate(current,previous):
    precision=current['sales_precision'];interval=None;delta=None
    if previous is not None:
        elapsed=sample_time(current)-sample_time(previous)
        seconds=Decimal(elapsed.days*86400+elapsed.seconds)+Decimal(elapsed.microseconds)/Decimal(1000000)
        interval=seconds/Decimal(3600);delta=current['sales_value']-previous['sales_value']
    reason=None
    if current.get('_time_conflict'):reason='SAMPLING_TIME_CONFLICT'
    elif previous is None:reason='ONLY_ONE_OBSERVATION'
    elif sample_time(current)-sample_time(previous)<=timedelta(hours=6):reason='INTERVAL_TOO_SHORT'
    elif precision!=previous['sales_precision']:reason='MIXED_PRECISION'
    elif precision=='approximate' and not _approx_compatible(current,previous):reason='APPROXIMATE_VERSION_MISMATCH'
    elif delta<0:reason='SALES_DECREASE'
    return {'previous_observation_id':previous['id'] if previous else None,
            'current_observation_id':current['id'],'previous_value':previous['sales_value'] if previous else None,
            'current_value':current['sales_value'],'delta_value':delta if reason is None else None,
            'interval_hours':interval,'estimated_24h_growth':Decimal(delta)*24/interval if reason is None else None,
            'input_precision':precision if previous is None or precision==previous['sales_precision'] else 'mixed',
            'rank_eligible':reason is None,'ineligible_reason':reason}


def _signature_value(value):
    return value.astimezone(UTC).isoformat() if isinstance(value,datetime) else str(value)


def append_metric(conn,kind,platform_id,current,previous,*,version):
    is_v3=version.split('-')[2]=='v3'
    if is_v3 and '_v3_values' not in current:
        raise CoreError('GROWTH_POLICY_MISMATCH','validation')
    values=dict(current['_v3_values']) if is_v3 else evaluate(current,previous)
    signature=checksum({'current':{k:_signature_value(current.get(k)) for k in ('observation_key','payload_digest','producer_observed_at','sales_value','sales_precision','parser_version','normalization_version')},
                       'previous':{k:_signature_value(previous.get(k)) for k in ('observation_key','payload_digest','producer_observed_at','sales_value','sales_precision','parser_version','normalization_version')} if previous else None,
                       'reason':values['ineligible_reason'],'algorithm':'strict-over-6h-v2'})
    if is_v3:
        context=current['_v3_context']
        signature=checksum(context)
        values['policy_context']=__import__('json').loads(__import__('json').dumps(context,default=str))
    values.update(target_type=kind,target_platform_id=platform_id,calculation_version=version,input_digest=signature)
    for key,scale in [('interval_hours','0.00000001'),('estimated_24h_growth','0.0001')]:
        if values[key] is not None:values[key]=values[key].quantize(Decimal(scale))
    row=conn.execute(select(growth_metrics).where(growth_metrics.c.target_type==kind,
        growth_metrics.c.target_platform_id==platform_id,growth_metrics.c.current_observation_id==current['id'],
        growth_metrics.c.calculation_version==version)).mappings().first()
    if row is not None:
        if row['input_digest']!=signature:raise CoreError('GROWTH_INPUT_CHANGED','conflict',message='历史输入已变化，需要新计算版本')
        metric_id=row['id']
    else:
        metric_id=conn.scalar(insert(growth_metrics).values(**values).returning(growth_metrics.c.id))
    from .anomalies import ANOMALIES,protect_inputs
    if values['ineligible_reason'] in ANOMALIES|{'POST_ANOMALY_BASELINE'}:
        from .policy_v3 import input_summary
        summaries=[input_summary(kind,r) for r in (previous,current) if r is not None]
        summaries+=(current.get('_v3_context') or {}).get('anomaly_inputs',[])
        summaries=list({(r['id'],r['logical_key']):r for r in summaries}.values())
        protect_inputs(conn,kind,platform_id,metric_id,version,values['ineligible_reason'],summaries)
    return {'status':'rank_eligible' if values['rank_eligible'] else 'baseline_only' if values['ineligible_reason'] in ('ONLY_ONE_OBSERVATION','INTERVAL_TOO_SHORT') else 'ineligible',
            'metric_id':metric_id,**values}


def recalculate(conn,kind,platform_id,*,current_id=None,version=None):
    current,previous=pair(conn,kind,platform_id,current_id=current_id,version=version)
    if current is None:return {'status':'baseline_only','current_observation_id':None}
    return append_metric(conn,kind,platform_id,current,previous,version=version or active_version())
