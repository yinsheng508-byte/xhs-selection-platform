"""Minimal invited accounts, revocable opaque sessions and a public API allowlist."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from starlette.concurrency import run_in_threadpool

from xhs_platform.contracts.core import CoreError

from .schema import accounts, profiles, sessions

COOKIE = "xhs_workbench_session"
VISITOR_COOKIE = "xhs_workbench_visitor"


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
    return f"scrypt${salt}${derived}"


def password_ok(password, encoded):
    _, salt, _ = encoded.split("$")
    return hmac.compare_digest(password_hash(password, salt), encoded)


def invite(conn, username, password, role="student"):
    username = username.strip()
    if (
        not 2 <= len(username) <= 64
        or not 10 <= len(password) <= 256
        or role not in ("student", "operator")
    ):
        raise CoreError("INVALID_ACCOUNT", "validation", message="账号2—64字，口令至少10位")
    return conn.scalar(
        insert(accounts)
        .values(username=username, password_hash=password_hash(password), role=role)
        .returning(accounts.c.id)
    )


def login(conn, username, password):
    row = (
        conn.execute(select(accounts).where(accounts.c.username == username).with_for_update())
        .mappings()
        .first()
    )
    now = conn.scalar(select(func.clock_timestamp()))
    allowed = row and row["enabled"] and not (row["locked_until"] and row["locked_until"] > now)
    valid = password_ok(
        password, row["password_hash"] if row else password_hash("dummy-invitation")
    )
    if not allowed or not valid:
        if row and allowed:
            failed = row["failed_logins"] + 1
            conn.execute(
                update(accounts)
                .where(accounts.c.id == row["id"])
                .values(
                    failed_logins=failed,
                    locked_until=now + timedelta(minutes=15) if failed >= 5 else None,
                )
            )
        return None
    conn.execute(
        update(accounts)
        .where(accounts.c.id == row["id"])
        .values(failed_logins=0, locked_until=None)
    )
    return new_session(conn, row["id"], now)


def new_session(conn, account_id, now=None):
    now = now or conn.scalar(select(func.clock_timestamp()))
    token = secrets.token_urlsafe(32)
    conn.execute(
        insert(sessions).values(
            token_hash=token_hash(token), account_id=account_id, expires_at=now + timedelta(days=7)
        )
    )
    return token


def valid_browser_key(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is not None


def browser_key_for(account, visitor):
    """Only expose a recovery secret that already belongs to this browser account."""
    if (account["role"] == "student" and valid_browser_key(visitor)
            and hmac.compare_digest(account["username"].encode(), ("visitor-" + token_hash(visitor)[:56]).encode())):
        return visitor
    return None


def login_shared(conn, password, encoded, visitor=None, learner_name=None, browser_key=None):
    """A shared entry secret grants student access; an opaque cookie retains browser quota."""
    if not encoded or not password_ok(password, encoded):
        return None
    if not valid_browser_key(visitor):
        visitor = browser_key if valid_browser_key(browser_key) else secrets.token_urlsafe(32)
    username = "visitor-" + token_hash(visitor)[:56]
    conn.execute(
        pg_insert(accounts)
        .values(
            username=username,
            password_hash=password_hash(secrets.token_urlsafe(32)),
            role="student",
        )
        .on_conflict_do_nothing(index_elements=[accounts.c.username])
    )
    row = (
        conn.execute(
            select(accounts.c.id, accounts.c.role, accounts.c.enabled)
            .where(accounts.c.username == username)
            .with_for_update()
        )
        .mappings()
        .one()
    )
    if not row["enabled"] or row["role"] != "student":
        return None
    if learner_name:
        conn.execute(
            pg_insert(profiles)
            .values(account_id=row["id"], display_name=learner_name)
            .on_conflict_do_update(
                index_elements=[profiles.c.account_id], set_={"display_name": learner_name}
            )
        )
    return new_session(conn, row["id"]), visitor


def identity(conn, token):
    if not token or len(token) > 256:
        return None
    row = (
        conn.execute(
            select(accounts.c.id, accounts.c.username, accounts.c.role, profiles.c.display_name)
            .select_from(
                accounts.join(sessions, accounts.c.id == sessions.c.account_id).outerjoin(
                    profiles, profiles.c.account_id == accounts.c.id
                )
            )
            .where(
                sessions.c.token_hash == token_hash(token),
                sessions.c.expires_at > func.clock_timestamp(),
                accounts.c.enabled.is_(True),
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def logout(conn, token):
    if token:
        conn.execute(delete(sessions).where(sessions.c.token_hash == token_hash(token)))


def user(request: Request):
    from fastapi import HTTPException

    value = getattr(request.state, "workbench_user", None)
    if value is None:
        raise HTTPException(401, "请先输入访问密码")
    return value


def install_guard(app, settings):
    def read_identity(token):
        # Database pool checkout must not block the ASGI event loop: endpoint
        # dependency cleanup may need that loop to return an occupied connection.
        with app.state.engine.begin() as conn:
            return identity(conn, token)

    @app.middleware("http")
    async def protect(request, call_next):
        if not settings.workbench_enabled:
            return await call_next(request)
        path, method = request.url.path, request.method
        if method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            expected = (
                settings.workbench_origin
                or f"{request.url.scheme}://{request.headers.get('host', '')}"
            )
            if origin and origin != expected:
                return JSONResponse(
                    {"error": {"code": "ORIGIN_DENIED", "message": "请求来源无效"}}, status_code=403
                )
        if path in ("/health", "/api/v1/health", "/api/v1/workbench/login"):
            return await call_next(request)
        account = await run_in_threadpool(read_identity, request.cookies.get(COOKIE))
        if account is None:
            return JSONResponse(
                {"error": {"code": "LOGIN_REQUIRED", "message": "请先登录"}}, status_code=401
            )
        if (
            path == "/api/v1/workbench/submissions"
            and method == "POST"
            and account["username"].startswith("visitor-")
            and not account.get("display_name")
        ):
            return JSONResponse(
                {"error": {"code": "LEARNER_NAME_REQUIRED", "message": "请重新登录并填写学员名称"}},
                status_code=401,
            )
        request.state.workbench_user = account
        if path.startswith("/api/v1/workbench/manage/"):
            if account["role"] != "operator":
                return JSONResponse({"error": {"code": "FORBIDDEN", "message": "仅运营可操作"}}, status_code=403)
            return await call_next(request)
        if (
            (settings.workbench_catalog_database_url or settings.workbench_database_mode == "single")
            and method not in ("GET", "HEAD", "OPTIONS")
            and path
            not in (
                "/api/v1/workbench/logout",
                "/api/v1/workbench/submissions",
                "/api/v1/workbench/favorites",
            )
        ):
            return JSONResponse(
                {"error": {"code": "READ_ONLY_PREVIEW", "message": "当前为真实采集数据只读预览"}},
                status_code=403,
            )
        if account["role"] == "operator":
            return await call_next(request)
        allowed = path in (
            "/api/v1/workbench/me",
            "/api/v1/workbench/logout",
            "/api/v1/workbench/submissions",
            "/api/v1/workbench/favorites",
        )
        allowed = (
            allowed
            or method == "GET"
            and (
                path == "/api/v1/product-categories"
                or path.startswith("/api/v1/workbench/submissions/")
                or path in ("/api/v1/workbench/overview","/api/v1/workbench/dataset")
                or path.startswith(("/api/v1/monitoring/goods", "/api/v1/monitoring/shops"))
            )
        )
        if not allowed:
            return JSONResponse(
                {"error": {"code": "FORBIDDEN", "message": "无权访问此操作"}}, status_code=403
            )
        return await call_next(request)
