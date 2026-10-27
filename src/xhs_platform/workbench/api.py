from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, Query, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, update

from xhs_platform.tasks.api import connection
from xhs_platform.web_query.connection import read_connection

from . import auth, service
from .link_resolver import resolve_link
from .schema import accounts, favorites, sessions

router = APIRouter(prefix="/api/v1/workbench", tags=["student-workbench"])
WRITE = Depends(connection, scope="function")
READ = Depends(read_connection)
ACCOUNT = Depends(auth.user)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str | None = Field(default=None, min_length=2, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    learner_name: str | None = Field(default=None, max_length=64)
    browser_key: str | None = Field(default=None, min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]{43}$")

    @field_validator("learner_name")
    @classmethod
    def clean_name(cls, value):
        if value is not None and not value.strip():
            raise ValueError("请填写学员名称")
        return value.strip() if value else None


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link: str = Field(max_length=2048)
    idempotency_key: str = Field(min_length=8, max_length=100)


class Invitation(Login):
    username: str = Field(min_length=2, max_length=64)
    role: str = "student"


@router.post("/login")
def login(body: Login, request: Request, conn=WRITE):
    visitor = None
    if body.username is not None:
        token = auth.login(conn, body.username, body.password)
    else:
        if not body.learner_name:
            return JSONResponse(
                {"error": {"code": "LEARNER_NAME_REQUIRED", "message": "请填写学员名称"}},
                status_code=400,
            )
        secret = request.app.state.workbench_entry_password_hash
        result = auth.login_shared(
            conn,
            body.password,
            secret.get_secret_value() if secret else None,
            request.cookies.get(auth.VISITOR_COOKIE),
            body.learner_name,
            browser_key=body.browser_key,
        )
        token, visitor = result if result else (None, None)
    if token is None:
        return JSONResponse(
            {
                "error": {
                    "code": "LOGIN_FAILED",
                    "message": "密码不正确，请检查后重试",
                }
            },
            status_code=401,
        )
    response = JSONResponse(
        {"status": "ok", **({"browser_key": visitor} if visitor else {})},
        headers={"Cache-Control": "no-store"},
    )
    response.set_cookie(
        auth.COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=request.app.state.workbench_secure_cookie,
        max_age=7 * 86400,
    )
    if visitor:
        response.set_cookie(
            auth.VISITOR_COOKIE,
            visitor,
            httponly=True,
            samesite="strict",
            secure=request.app.state.workbench_secure_cookie,
            max_age=365 * 86400,
        )
    return response


@router.get("/me")
def me(request: Request, response: Response, account=ACCOUNT, conn=READ):
    response.headers["Cache-Control"] = "no-store"
    return {
        "browser_key": auth.browser_key_for(account, request.cookies.get(auth.VISITOR_COOKIE)),
        "account": {
            "username": account.get("display_name")
            or ("学员" if account["username"].startswith("visitor-") else account["username"]),
            "role": account["role"],
            "needs_name": account["username"].startswith("visitor-")
            and not account.get("display_name"),
        },
        "quota": service.quota(conn, account["id"]),
        "preview_label": request.app.state.workbench_preview_label,
        "schedule_hour": request.app.state.monitor_schedule_hour,
        "data_mode": "collected" if request.app.state.catalog_preview or getattr(request.app.state,"single_database",False) else "monitor",
    }


@router.post("/logout")
def logout(request: Request, response: Response, account=ACCOUNT, conn=WRITE):
    auth.logout(conn, request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE)
    return {"status": "ok"}


@router.post("/submissions")
def submit(body: Submission, request: Request, account=ACCOUNT, conn=WRITE):
    target = resolve_link(body.link)
    known_seller = None
    catalog = getattr(request.app.state, "catalog_engine", None)
    if catalog is not None:
        from sqlalchemy import select

        from xhs_platform.categories.schema import goods_categories
        from xhs_platform.db.catalog_schema import goods
        if target.kind == "goods":
            query = select(goods.c.seller_id).where(
                goods.c.goods_id == target.platform_id, goods.c.deleted_at.is_(None)
            )
            if request.app.state.catalog_category_id:
                query = query.join(
                    goods_categories, goods_categories.c.goods_id == goods.c.goods_id
                ).where(goods_categories.c.category_id == request.app.state.catalog_category_id)
            with catalog.connect() as source:
                known_seller = source.scalar(query)
    return service.submit(conn, account, target.canonical_url, body.idempotency_key, known_seller=known_seller)


@router.get("/submissions")
def submissions(account=ACCOUNT, conn=READ, limit: int = Query(default=50, ge=1, le=100),
                cursor: str | None = Query(default=None, max_length=2048),
                stage: Literal["all", "pending"] = "all", dataset_id: UUID | None = None,
                kind: Literal["goods", "shop"] | None = None):
    return service.own_submissions(conn, account["id"], limit=limit, cursor=cursor, stage=stage, dataset_id=str(dataset_id) if dataset_id else None, kind=kind)


@router.get("/submissions/{submission_id}")
def submission_receipt(submission_id: UUID, account=ACCOUNT, conn=READ):
    from sqlalchemy import select
    row = conn.execute(select(service.submissions).where(
        service.submissions.c.id == submission_id, service.submissions.c.account_id == account["id"])).mappings().first()
    if row is None:
        raise HTTPException(404, "Submission not found")
    return service.receipt(conn, row)


@router.post("/invitations")
def invite(body: Invitation, account=ACCOUNT, conn=WRITE):
    # Also enforced in middleware; leave service use explicit.
    if account["role"] != "operator":
        from fastapi import HTTPException

        raise HTTPException(403)
    return {"account_id": str(auth.invite(conn, body.username, body.password, body.role))}


@router.post("/accounts/{account_id}/disable")
def disable(account_id: int, account=ACCOUNT, conn=WRITE):
    if account["role"] != "operator":
        from fastapi import HTTPException

        raise HTTPException(403)
    conn.execute(update(accounts).where(accounts.c.id == account_id).values(enabled=False))
    conn.execute(delete(sessions).where(sessions.c.account_id == account_id))
    return {"status": "disabled"}


@router.get("/overview")
def overview(account=ACCOUNT, conn=READ):
    from .overview import overview

    return overview(conn)


class Favorite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_type: Literal["goods", "shop"]
    platform_id: str = Field(min_length=1, max_length=256)
    enabled: bool


@router.post("/favorites")
def favorite(body: Favorite, request: Request, account=ACCOUNT, conn=WRITE):
    from contextlib import ExitStack

    from sqlalchemy.dialects.postgresql import insert

    from xhs_platform.web_query.detail import require_target

    if body.enabled:
        with ExitStack() as stack:
            catalog = getattr(request.app.state, "catalog_engine", None)
            source = stack.enter_context(catalog.connect()) if catalog else conn
            source.info["include_collected"] = catalog is not None
            source.info["catalog_category_id"] = (
                request.app.state.catalog_category_id if catalog else None
            )
            source.info["workbench_visibility"] = {
                "account": account,
                "primary": conn,
                "catalog": catalog is not None,
                "members": {},
            }
            try:
                require_target(source, body.target_type, body.platform_id)
            finally:
                for key in ("include_collected", "catalog_category_id", "workbench_visibility"):
                    source.info.pop(key, None)
        conn.execute(
            insert(favorites)
            .values(
                account_id=account["id"], target_type=body.target_type, platform_id=body.platform_id
            )
            .on_conflict_do_nothing()
        )
    else:
        conn.execute(
            delete(favorites).where(
                favorites.c.account_id == account["id"],
                favorites.c.target_type == body.target_type,
                favorites.c.platform_id == body.platform_id,
            )
        )
    return {"is_favorite": body.enabled}


@router.get('/dataset')
def current_dataset(account=ACCOUNT, conn=READ):
    from xhs_platform.display.service import resolve
    from datetime import UTC,datetime
    row=resolve(conn)
    if not row:return {'dataset_id':None,'status':'preparing'}
    from datetime import time,timedelta
    from zoneinfo import ZoneInfo
    from xhs_platform.display.schema import datasets
    from sqlalchemy import select
    now=datetime.now(ZoneInfo('Asia/Shanghai'))
    expected=datetime.combine(now.date(),time(8),now.tzinfo)
    if now<expected:expected-=timedelta(days=1)
    report=conn.execute(select(datasets.c.state,datasets.c.cutoff).where(datasets.c.slot_key==f'{expected.date()}:main')).first()
    status='published' if row['published_at']>=expected else 'unchanged' if report and report.state=='unchanged' else 'delayed'
    return {'dataset_id':str(row['id']),'published_at':row['published_at'],'data_cutoff':row['cutoff'],
        'status':status,'last_publication_check':report.cutoff if report else None}
