"""Deterministic display-counter policy: compatible inputs and anomaly segments."""
from collections import defaultdict
from datetime import UTC, timedelta
from decimal import Decimal

from .source_basis import BASIS_VERSION, source_basis

POLICY = {'name':'monitor-growth-v3','basis_version':BASIS_VERSION,
          'daily_hours':[6,24,36],'weekly_hours':[156,168,180],
          'exact_only':True,'anomaly_reset':'next-valid-baseline-v2-identity'}


def identity_barrier(row):
    return (row.get('source_context') or {}).get('identity_conflict') is True or row.get('error_code') in {
        'MONITOR_IDENTITY_MISMATCH','MONITOR_COMPONENT_CONFLICT','SELLER_IDENTITY_CONFLICT'}


def at(row):
    return row.get('producer_observed_at') or row['observed_at']


def logical(row):
    return (row.get('source_context') or {}).get('original_key') or row['observation_key']


def hours(current, previous):
    gap=at(current)-at(previous)
    return (Decimal(gap.days*86400+gap.seconds)+Decimal(gap.microseconds)/1000000)/3600


def input_summary(kind,row):
    if row is None:return None
    return {k: row.get(k) for k in ('id','observation_key','payload_digest','sales_value','sales_text','sales_precision',
        'parser_version','normalization_version','evidence_ref','response_sha256','fetch_status','error_code')} | {
        'observed_at':at(row).astimezone(UTC).isoformat(),'logical_key':logical(row),'source_basis':source_basis(kind,row),
        'identity_conflict':identity_barrier(row)}


def prepare(kind,current,history):
    """Return one immutable calculation and the selected independent predecessor."""
    now=at(current);basis=source_basis(kind,current)
    rows=[dict(r) for r in history if ((r.get('fetch_status') in ('success','partial_success')
          and r.get('sales_value') is not None) or identity_barrier(r)) and at(r)<=now
          and (source_basis(kind,r) is not None or r.get('origin')=='native_monitor')]
    # Copies never become extra samples. A native record is preferred to its migrated copy.
    by_key={}
    for row in sorted(rows,key=lambda r:(r.get('origin')!='native_monitor',r['id'])):
        by_key.setdefault(logical(row),row)
    rows=sorted(by_key.values(),key=lambda r:(at(r),logical(r),r['id']))
    groups=defaultdict(list)
    for row in rows:groups[at(row)].append(row)
    segment=0;previous=None;waiting=False;members=[];triggers=[];current_reason=None
    for stamp,group in sorted(groups.items()):
        if len(group)==1 and identity_barrier(group[0]):
            triggers=[input_summary(kind,r) for r in (previous,group[0]) if r is not None]
            waiting=True;segment+=1;members=[]
            if logical(group[0])==logical(current):current_reason='SAMPLING_TIME_CONFLICT';break
            continue
        # Simultaneous incompatible fields are source conflicts, never a larger-count tie breaker.
        conflicts=any(identity_barrier(r) for r in group) or len({(source_basis(kind,r),r['sales_value'],r['sales_precision']) for r in group})>1
        row=next((r for r in group if logical(r)==logical(current)),group[-1])
        reason=None
        if conflicts:
            reason='SAMPLING_TIME_CONFLICT';waiting=True;segment+=1;members=[]
            triggers.extend(input_summary(kind,r) for r in group)
        elif previous and source_basis(kind,row)!=source_basis(kind,previous):
            reason='SOURCE_CHANGED';waiting=False;segment+=1;members=[row]
            triggers=[input_summary(kind,previous),input_summary(kind,row)]
        elif previous and row['sales_value']<previous['sales_value']:
            reason='SALES_DECREASE';waiting=True;segment+=1;members=[]
            triggers=[input_summary(kind,previous),input_summary(kind,row)]
        elif waiting:
            reason='POST_ANOMALY_BASELINE';waiting=False;segment+=1;members=[row]
        elif previous and row['sales_precision']!=previous['sales_precision']:
            reason='MIXED_PRECISION';segment+=1;members=[row]
        else:
            members.append(row)
        if logical(row)==logical(current):
            current_reason=reason
            break
        previous=row
    candidates=[r for r in members if logical(r)!=logical(current) and r['sales_precision']=='exact'
                and source_basis(kind,r)==basis and at(r)<now]
    def choose(target,low,high,strict_low=False):
        eligible=[r for r in candidates if (hours(current,r)>low if strict_low else hours(current,r)>=low)
                  and hours(current,r)<=high]
        return min(eligible,key=lambda r:(abs(hours(current,r)-target),-at(r).timestamp(),logical(r))) if eligible else None
    prev=choose(Decimal(24),Decimal(6),Decimal(36),True)
    reason=current_reason
    if basis is None:reason='SOURCE_UNCALIBRATED'
    elif current.get('_time_conflict'):reason='SAMPLING_TIME_CONFLICT'
    elif reason is None and current['sales_precision']!='exact':reason='APPROXIMATE_COUNTER'
    elif reason is None and prev is None:
        reason=('INTERVAL_TOO_SHORT' if candidates and all(hours(current,r)<=6 for r in candidates)
                else 'INTERVAL_TOO_LONG' if candidates else 'ONLY_ONE_OBSERVATION')
    if reason:prev=None
    interval=hours(current,prev) if prev else None
    delta=current['sales_value']-prev['sales_value'] if prev else None
    weekly=choose(Decimal(168),Decimal(156),Decimal(180)) if basis and current['sales_precision']=='exact' and not current_reason else None
    context={'policy':POLICY,'source_basis':basis,'segment':segment,
             'metric_status':'calculated' if reason is None else 'baseline_only' if reason in ('ONLY_ONE_OBSERVATION','POST_ANOMALY_BASELINE','SOURCE_CHANGED') else 'ineligible',
             'current':input_summary(kind,current),'previous':input_summary(kind,prev),'anomaly_inputs':triggers,
             'seven_day':{'start':input_summary(kind,weekly),'end':input_summary(kind,current),
                          'interval_hours':str(hours(current,weekly)) if weekly else None,
                          'value':current['sales_value']-weekly['sales_value'] if weekly else None,
                          'reason':None if weekly else reason or 'SEVEN_DAY_ACCUMULATING'}}
    values={'previous_observation_id':prev['id'] if prev else None,'current_observation_id':current['id'],
            'previous_value':prev['sales_value'] if prev else None,'current_value':current['sales_value'],
            'delta_value':delta,'interval_hours':interval,'estimated_24h_growth':Decimal(delta)*24/interval if prev else None,
            'input_precision':current['sales_precision'],'rank_eligible':reason is None,'ineligible_reason':reason}
    return values,context,prev
