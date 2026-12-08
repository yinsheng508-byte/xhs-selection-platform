"""Offline work runs even while collection is held, paused, or its Worker exits."""
from datetime import UTC, datetime
from zoneinfo import ZoneInfo
from sqlalchemy import select
from xhs_platform.db.task_schema import tasks
from xhs_platform.workbench.import_jobs import process_pending
from xhs_platform.workbench.service import reconcile
from .service import build, publish
from .schema import datasets


def offline_tick(engine,root,*,at=None,access_state=None):
    if access_state is None:
        from xhs_platform.monitoring.access_state import AccessState
        access_state=AccessState(__import__('pathlib').Path(root)/'monitor/access-state.json')
    from xhs_platform.monitoring.retention import expire_bodies
    from xhs_platform.monitoring.growth_jobs import process_pending as calculate
    calculate(engine,root,limit=100)
    from xhs_platform.monitoring.journal import reconcile_committed
    from xhs_platform.monitoring.request_retention import expire_growth_audits, expire_request_logs
    result={'request_logs':expire_request_logs(engine,access_state=access_state),'growth_audits':expire_growth_audits(engine,root,limit=2000),'journals':reconcile_committed(engine,__import__('pathlib').Path(root)/'monitor/responses'),'imports':process_pending(engine,root,limit=2),'retention':expire_bodies(engine,root,limit=100),'editions':expire_editions(engine)}
    with engine.begin() as conn:reconcile(conn,plan_missing=False)
    now=(at or datetime.now(UTC)).astimezone(ZoneInfo('Asia/Shanghai'))
    with engine.connect() as c:
        building=c.scalar(select(datasets.c.id).where(datasets.c.state=='building'))
        statuses=list(c.scalars(select(tasks.c.status).where(tasks.c.idempotency_key.like(
            f'monitor-due:%:{now.date().isoformat()}%'))))
    if building:result['publication']=publish(engine,building)
    elif now.hour>=8:
        if _coverage_ready(engine,at=at):
            result['publication']=build(engine,f'{now.date()}:main')
        else:
            result['publication']='skipped_pending'
        if statuses and all(s in ('completed','partial_completed','failed','cancelled') for s in statuses):
            result['revision']=build(engine,f'{now.date()}:revision')
    return result


def _coverage_ready(engine,*,at=None,threshold=1):
    """Require at least threshold valid items for both goods and shop before main publish."""
    from xhs_platform.monitoring.reconciliation import cohort_report
    with engine.connect() as c:
        for kind in ('goods','shop'):
            report=cohort_report(c,kind,at=at)
            if report.get('counts',{}).get('valid',0)<threshold:
                return False
    return True


def expire_editions(engine,*,now=None):
    """Retain current, latest rollback and building rows; expire only rebuildable copies."""
    from datetime import timedelta
    from sqlalchemy import delete,update,func,text
    from .schema import items
    with engine.begin() as c:
        c.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':'display-edition-build'})
        previous=c.scalar(select(datasets.c.id).where(datasets.c.state=='superseded').order_by(datasets.c.cutoff.desc()).limit(1))
        old=list(c.scalars(select(datasets.c.id).where(datasets.c.state.in_(('superseded','failed')),
            datasets.c.cutoff<(now or datetime.now(UTC))-timedelta(hours=24),datasets.c.id!=previous if previous else True)))
        if old:
            c.execute(update(datasets).where(datasets.c.id.in_(old)).values(state='expired'))
            c.execute(delete(items).where(items.c.dataset_id.in_(old)))
        return {'expired':len(old),'retained_rollback':str(previous) if previous else None}
