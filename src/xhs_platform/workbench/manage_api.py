"""Existing operator sessions manage catalog imports; students have no access."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from starlette.concurrency import run_in_threadpool

from xhs_platform.tasks.api import connection
from xhs_platform.workbench import auth, imports, management

router = APIRouter(prefix="/api/v1/workbench/manage", tags=["workbench-operator"])


def operator(request: Request):
    account = auth.user(request)
    if account["role"] != "operator":
        raise HTTPException(403, "仅运营可操作")
    return account


@router.post("/imports")
async def upload(
    request: Request,
    kind: Literal["goods", "shop"],
    filename: str = Query(max_length=256),
    sheet: str | None = Query(default=None, max_length=31),
    account=Depends(operator),
):
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > imports.MAX_BYTES:
            raise HTTPException(413, "文件须小于20MiB")

    def store():
        if filename.lower().endswith('.xhshistory'):
            from xhs_platform.workbench.history_uploads import register
            return register(request.app.state.monitor_data_root, bytes(content))
        parsed = imports.parse_file(bytes(content), filename, kind, sheet)
        if len(parsed["records"]) > 1000:
            from .import_jobs import register
            return register(request.app.state.engine, request.app.state.monitor_data_root, parsed, account)
        with request.app.state.engine.begin() as conn:
            return imports.store_batch(conn, parsed, account)

    return await run_in_threadpool(store)


@router.get("/imports")
def list_imports(
    kind: Literal["goods", "shop"],
    account=Depends(operator),
    conn=Depends(connection, scope="function"),
):
    return imports.batches(conn, kind)


@router.get("/catalog")
def catalog(
    kind: Literal["goods", "shop"],
    view: Literal["uploaded", "monitored"] = "uploaded",
    batch_id: str | None = Query(default=None, pattern="^[a-f0-9]{64}$"),
    offset: int = Query(default=0, ge=0),
    search: str = Query(default="", max_length=256),
    account=Depends(operator),
    conn=Depends(connection, scope="function"),
):
    return imports.catalog_page(conn, kind, batch_id, offset, search, view)


class Enrollment(BaseModel):
    kind: Literal["goods", "shop"]
    ids: list[str] = Field(default_factory=list, max_length=50000)
    batch_id: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    request_id: str = Field(min_length=1, max_length=100, pattern="^[a-zA-Z0-9_-]+$")

    @model_validator(mode="after")
    def selection(self):
        if bool(self.ids) == bool(self.batch_id):
            raise ValueError("Select IDs or a batch")
        return self


@router.post("/enroll")
def enroll(body: Enrollment, account=Depends(operator), conn=Depends(connection, scope="function")):
    return management.enroll(conn, account, body.kind, body.ids, body.batch_id, body.request_id)


class Control(BaseModel):
    kind: Literal["goods", "shop"]
    platform_id: str = Field(min_length=1, max_length=128)
    action: Literal["pause", "resume", "remove", "skip-next"]


@router.post("/control")
def control(body: Control, account=Depends(operator), conn=Depends(connection, scope="function")):
    return management.control(conn, body.kind, body.platform_id, body.action)


@router.get("/status")
def status(request: Request, account=Depends(operator)):
    import json
    from datetime import UTC, datetime

    from xhs_platform.monitoring.access_state import AccessState
    from xhs_platform.monitoring.status import collect_status

    result = collect_status(
        request.app.state.engine, access_state=AccessState(request.app.state.monitor_access_state),include_business=True
    )
    runtime = {}
    for process, filename in [("worker", "worker-heartbeat.json"), ("scheduler", "scheduler.json")]:
        try:
            value = json.loads(
                (request.app.state.monitor_data_root / "monitor" / filename).read_text()
            )
            age = (datetime.now(UTC) - datetime.fromisoformat(value["at"])).total_seconds()
            runtime[process] = {
                "status": "running" if 0 <= age <= 90 else "stale",
                "at": value["at"],
                "source_revision":value.get("source_revision","unknown"),
            }
        except (OSError, ValueError, KeyError, TypeError):
            runtime[process] = {"status": "unknown", "at": None}
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    catalog_state = "primary"
    if request.app.state.catalog_engine is not None:
        try:
            with request.app.state.catalog_engine.connect() as catalog:
                catalog.execute(text("SELECT 1"))
            catalog_state = "ready"
        except SQLAlchemyError:
            catalog_state = "unavailable"
    import os,shutil
    disk=shutil.disk_usage(request.app.state.monitor_data_root)
    result['storage']={'total':disk.total,'used':disk.used,'free':disk.free,'used_percent':round(100*disk.used/disk.total,1),'scope':'shared host filesystem'}
    result['source_revision']=os.environ.get('XHS_RELEASE_SHA','unknown')
    try:
        summary=json.loads((request.app.state.monitor_data_root/'monitor/backup-status.json').read_text())
        result['backup']={k:summary.get(k) for k in ('status','created_at','backup_id','offsite_verified','offsite_verified_at','error_type')}
    except (OSError,ValueError):result['backup']={'status':'unknown'}
    result.update(
        runtime=runtime,
        catalog=catalog_state,
        schedule_hour=request.app.state.monitor_schedule_hour,
    )
    return result


@router.get('/imports/history')
def history_packages(request: Request, account=Depends(operator)):
    from xhs_platform.workbench.history_uploads import list_packages
    return list_packages(request.app.state.engine,request.app.state.monitor_data_root)


@router.get('/imports/jobs')
def import_jobs(request: Request, account=Depends(operator)):
    from .import_jobs import list_jobs
    return list_jobs(request.app.state.engine, request.app.state.monitor_data_root)


@router.post('/imports/history/{batch_id}:apply')
async def apply_history(batch_id: str, request: Request, account=Depends(operator)):
    from xhs_platform.workbench.history_import import apply_package
    from xhs_platform.workbench.history_uploads import package_path
    path=package_path(request.app.state.monitor_data_root,batch_id)
    return await run_in_threadpool(apply_package,request.app.state.engine,path,
        data_root=request.app.state.monitor_data_root,actor=str(account['id']),max_batches=2)


@router.get('/cohort/{kind}')
def cohort(kind: Literal['goods','shop'], request: Request, account=Depends(operator)):
    from sqlalchemy import text
    from xhs_platform.monitoring.reconciliation import cohort_report
    with request.app.state.engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn,conn.begin():
        conn.execute(text('SET TRANSACTION READ ONLY'))
        return cohort_report(conn,kind,include_items=True)


@router.get('/trace/{kind}/{platform_id}')
def attribution(kind: Literal['goods','shop'],platform_id: str,request: Request,account=Depends(operator)):
    from .operations import trace
    from sqlalchemy import text
    with request.app.state.engine.connect() as conn,conn.begin():
        conn.execute(text('SET TRANSACTION READ ONLY'))
        return trace(conn,kind,platform_id)
