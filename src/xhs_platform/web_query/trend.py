"""Read-only complete daily series and separately paginated original observations."""
import base64
import binascii
import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select, union_all

from xhs_platform.contracts.core import CoreError, utc_time
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.schema import growth_metrics
from xhs_platform.monitoring.targets import KEYS
from xhs_platform.monitoring.versions import active_version
from xhs_platform.web_query.pagination import decimal_row


def point_select(kind,platform_id,*,display=False):
    obs,key=OBS[kind],KEYS[kind];previous=obs.alias('trend_previous')
    reason=case((growth_metrics.c.id.is_(None),case(
        (obs.c.sales_value.is_(None),'NO_VALID_SALES'),
        ((obs.c.origin=='historical_import') & (obs.c.source_context['web_verified'].astext != 'true'),'HISTORY_INPUT_ONLY'),
        else_='CALCULATION_PENDING')),else_=growth_metrics.c.ineligible_reason)
    growth=growth_metrics.c.estimated_24h_growth
    metric_context=growth_metrics.c.policy_context
    if display:
        # Daily charts already carry their own IDs/times/values. Full replay
        # summaries remain in immutable metrics/audits, not repeated in every point.
        for name in ('policy','anomaly_inputs','current','previous','seven_day'):
            metric_context=metric_context.op('-')(name)
    if display and kind=='goods':
        unchanged=(growth_metrics.c.input_precision=='approximate') & (growth==0)
        growth=case((unchanged,None),else_=growth)
        reason=case((unchanged,'APPROXIMATE_UNCHANGED'),else_=reason)
    query=select(obs.c.id,obs.c[key].label('platform_id'),obs.c.producer_observed_at.label('observed_at'),
        obs.c.observed_at.label('stored_observed_at'),obs.c.received_at,obs.c.origin,
        obs.c.sales_value,obs.c.sales_text,obs.c.sales_precision,obs.c.fetch_status,
        obs.c.parser_version,obs.c.normalization_version,obs.c.extract_source,
        obs.c.error_code,obs.c.error_message,growth_metrics.c.previous_observation_id,
        previous.c.producer_observed_at.label('previous_observed_at'),
        growth_metrics.c.previous_value,growth_metrics.c.delta_value,growth_metrics.c.interval_hours,
        growth.label('estimated_24h_growth'),growth_metrics.c.input_precision,
        growth_metrics.c.calculation_version,metric_context.label('metric_context'),reason.label('ineligible_reason')).select_from(obs).outerjoin(
            growth_metrics,and_(growth_metrics.c.target_type==kind,
              growth_metrics.c.target_platform_id==obs.c[key],
              growth_metrics.c.current_observation_id==obs.c.id,
              growth_metrics.c.calculation_version==active_version())).outerjoin(
            previous,previous.c.id==growth_metrics.c.previous_observation_id).where(obs.c[key]==platform_id if platform_id is not None else True)
    if display and active_version().startswith('monitor-growth-v3'):
        query=query.where(obs.c.origin=='native_monitor')
    return query


def trend(conn,kind,platform_id,range_,*,cursor=None,limit=1000,granularity='raw'):
    if range_ not in {'7d','30d'} or not 1<=limit<=1000 or granularity not in {'raw','day'}:
        raise CoreError('INVALID_PAYLOAD','validation')
    from xhs_platform.web_query.detail import require_target
    from xhs_platform.workbench.visibility import target_connection
    require_target(conn,kind,platform_id);conn=target_connection(conn,kind,platform_id)
    if conn.info.get('display_dataset'):
        from xhs_platform.display.service import metadata
        from xhs_platform.display.schema import items
        edition=conn.info['display_dataset'];end=edition['cutoff']
        length=30 if range_=='30d' else 7;zone=ZoneInfo('Asia/Shanghai')
        start=datetime.combine(end.astimezone(zone).date()-timedelta(days=length-1),time.min,tzinfo=zone).astimezone(UTC)
        if cursor:raise CoreError('INVALID_CURSOR','validation')
        points=conn.scalar(select(items.c.trend).where(items.c.dataset_id==edition['id'],items.c.target_type==kind,items.c.platform_id==platform_id))
        points=[p for p in points if start<=utc_time(p['observed_at'])<=end]
        return {**metadata(conn),'platform_id':platform_id,'range':range_,'window_start':start,'window_end':end,
            'calculation_version':edition['calculation_version'],'granularity':'day','points':points,'next_cursor':None,'complete':True}
    obs=OBS[kind];now=conn.scalar(select(func.clock_timestamp()));end=now;anchor=None;version=active_version()
    if cursor:
        try:
            raw=json.loads(base64.b64decode(cursor,altchars=b'-_',validate=True))
            if not isinstance(raw,dict) or raw['resource']!=[kind,platform_id,range_] or raw.get('v')!=2 or type(raw.get('v')) is not int or not isinstance(raw['id'],str) or not raw['id'].isdecimal() or granularity!='raw':raise ValueError
            if raw['version']!=version:raise CoreError('TREND_VERSION_CHANGED','validation',message='指标版本已更新，请重新打开这段历史记录')
            end=utc_time(raw['end']);at=utc_time(raw['at']);id_=int(raw['id'])
            if end>now or not 1<=id_<=9223372036854775807:raise ValueError
            anchor=(at,id_)
        except (ValueError,TypeError,KeyError,UnicodeError,binascii.Error):
            raise CoreError('INVALID_CURSOR','validation') from None
    zone=ZoneInfo('Asia/Shanghai');length=30 if range_=='30d' else 7
    start=datetime.combine(end.astimezone(zone).date()-timedelta(days=length-1),time.min,tzinfo=zone).astimezone(UTC)
    query=point_select(kind,platform_id,display=granularity=='day').where(obs.c.producer_observed_at>=start,obs.c.producer_observed_at<=end)
    if granularity=='day':
        window=query.cte('trend_window');day=func.date(func.timezone('Asia/Shanghai',window.c.observed_at))
        valid=window.c.fetch_status.in_(('success','partial_success')) & window.c.sales_value.is_not(None)
        order=(window.c.observed_at.desc(),window.c.id.desc())
        sales=select(window.c.id,func.row_number().over(partition_by=day,order_by=order).label('position')).where(valid).subquery('daily_sales')
        growth=select(window.c.id,func.row_number().over(partition_by=day,order_by=order).label('position')).where(valid,window.c.estimated_24h_growth.is_not(None)).subquery('daily_growth')
        chosen=union_all(select(sales.c.id).where(sales.c.position==1),select(growth.c.id).where(growth.c.position==1))
        selected=select(window).where(window.c.id.in_(chosen)).order_by(window.c.observed_at,window.c.id)
        points=[decimal_row(row) for row in conn.execute(selected).mappings()]
        return {'platform_id':platform_id,'range':range_,'window_start':start,'window_end':end,
                'calculation_version':version,'granularity':'day','points':points,'next_cursor':None,'complete':True}
    if anchor:
        if not start<=anchor[0]<=end:raise CoreError('INVALID_CURSOR','validation')
        query=query.where(or_(obs.c.producer_observed_at>anchor[0],and_(obs.c.producer_observed_at==anchor[0],obs.c.id>anchor[1])))
    rows=list(conn.execute(query.order_by(obs.c.producer_observed_at,obs.c.id).limit(limit+1)).mappings())
    next_=None
    if len(rows)>limit:
        row=rows[limit-1]
        next_=base64.urlsafe_b64encode(json.dumps({'v':2,'resource':[kind,platform_id,range_],
           'version':version,'end':end.isoformat(),'at':row['observed_at'].isoformat(),'id':str(row['id'])}).encode()).decode()
    return {'platform_id':platform_id,'range':range_,'window_start':start,'window_end':end,
            'calculation_version':version,'granularity':'raw','points':[decimal_row(r) for r in rows[:limit]],
            'next_cursor':next_,'complete':next_ is None}
