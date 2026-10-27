"""Crash-resumable expiry of confirmed daily bodies; retain facts and all summaries."""
import hashlib
import json
from datetime import UTC,date,datetime
from pathlib import Path
from uuid import UUID
from sqlalchemy import insert,select,text
from xhs_platform.db.catalog_schema import evidence_files,operation_audits as audits
from xhs_platform.db.task_schema import tasks
from xhs_platform.monitoring.observations import TABLES as OBS
from xhs_platform.monitoring.targets import SHANGHAI

INTENT='monitor_body_expiry_intent'
DONE='monitor_body_expiry'


def _event(conn,operation,key,data):
    conn.execute(insert(audits).values(operation_type=operation,actor_type='system',target_type='evidence',
        target_ref=key,summary=json.dumps(data),affected_rows=1,result='success'))


def expire_bodies(engine,root,*,limit=1000,now=None):
    now=now or datetime.now(UTC);root=Path(root).resolve();directory=root/'evidence/monitoring-daily'
    result={'deleted':0,'bytes':0}
    if not directory.is_dir() or directory.is_symlink():return result
    with engine.connect() as conn:
        from .anomalies import protected_ids
        held=protected_ids(conn,now)
        done=audits.alias('expiry_done')
        pending=list(conn.scalars(select(audits.c.target_ref).where(audits.c.operation_type==INTENT,
            ~select(done.c.id).where(done.c.operation_type==DONE,done.c.target_ref==audits.c.target_ref).exists()).limit(limit)))
    ids=[identity for identity in dict.fromkeys(pending) if identity not in held]
    for folder in sorted(directory.iterdir()):
        if len(ids)>=limit:break
        if not folder.is_dir() or folder.is_symlink():continue
        try:
            if date.fromisoformat(folder.name)>=now.astimezone(SHANGHAI).date():continue
        except ValueError:continue
        for path in folder.glob('*.body'):
            if len(ids)>=limit:break
            if path.is_symlink() or not path.is_file():continue
            try:identity=str(UUID(path.stem))
            except ValueError:continue
            if identity in held:continue
            if identity not in ids:ids.append(identity)
    # A short per-file intent transaction precedes unlink. Re-entry after any
    # interruption rechecks the same receipt and acknowledges a missing file.
    for identity in ids:
        with engine.begin() as conn:
            conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':'daily-expiry:'+identity})
            if conn.scalar(select(audits.c.id).where(audits.c.operation_type==DONE,audits.c.target_ref==identity).limit(1)):continue
            row=conn.execute(select(evidence_files).where(evidence_files.c.id==UUID(identity),
                evidence_files.c.kind=='monitor_http_daily',evidence_files.c.delete_after<=now)).mappings().first()
            if not row:continue
            path=root/row['relative_path'];resolved=path.resolve()
            if path.is_symlink() or not resolved.is_relative_to(directory) or path.parent.is_symlink() or resolved.name!=identity+'.body':continue
            if row['task_id'] and conn.scalar(select(tasks.c.status).where(tasks.c.id==row['task_id'])) not in ('completed','partial_completed','failed','cancelled'):continue
            if any(conn.scalar(select(obs.c.id).where(obs.c.evidence_ref==row['id'],obs.c.fetch_status=='risk').limit(1)) for obs in OBS.values()):continue
            from .anomalies import protected
            if protected(conn,row['id'],now):continue
            intent=conn.scalar(select(audits.c.id).where(audits.c.operation_type==INTENT,audits.c.target_ref==identity).limit(1))
            if not intent:
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:continue
                _event(conn,INTENT,identity,{'relative_path':row['relative_path'],'sha256':row['sha256'],'bytes':row['size_bytes']})
            details=dict(row)
        with engine.begin() as conn:
            conn.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'),{'key':'daily-expiry:'+identity})
            # Recheck while holding the same lock used by anomaly registration.
            if protected(conn,identity,now):continue
            if path.exists():
                if not path.is_file() or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=details['sha256']:continue
                path.unlink()
            if not conn.scalar(select(audits.c.id).where(audits.c.operation_type==DONE,audits.c.target_ref==identity).limit(1)):
                _event(conn,DONE,identity,{'relative_path':details['relative_path'],'sha256':details['sha256'],'bytes':details['size_bytes'],'policy':'next Shanghai day'})
                result['deleted']+=1;result['bytes']+=details['size_bytes']
    return result
