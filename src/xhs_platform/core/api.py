import argparse
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from xhs_platform import __version__
from xhs_platform.core.config import Settings, load_settings
from xhs_platform.core.health import HealthReport
from xhs_platform.db.connection import check_database, make_engine


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    os.environ["XHS_MONITOR_SCHEDULE_HOUR"] = str(settings.monitor_schedule_hour)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = make_engine(settings)
        app.state.catalog_engine = None
        try:
            if settings.workbench_catalog_database_url:
                from sqlalchemy import create_engine, text
                app.state.catalog_engine = create_engine(
                    settings.workbench_catalog_database_url.get_secret_value(), pool_pre_ping=True,
                    pool_size=2, max_overflow=1, pool_timeout=3,
                    connect_args={"connect_timeout":3,"options":"-c default_transaction_read_only=on -c statement_timeout=10000"},
                )
                with app.state.catalog_engine.connect() as conn:
                    if conn.scalar(text("SELECT current_database()")) != settings.workbench_catalog_database:
                        raise RuntimeError("Catalog database identity mismatch")
            yield
        finally:
            if app.state.catalog_engine is not None:
                app.state.catalog_engine.dispose()
            app.state.engine.dispose()

    app = FastAPI(title="XHS Selection Platform", version=__version__, lifespan=lifespan)
    @app.middleware('http')
    async def freeze_growth_version(request,call_next):
        from xhs_platform.monitoring.versions import using_version
        with using_version(root=settings.monitor_data_root):
            return await call_next(request)

    from xhs_platform.workbench.api import router as workbench_router
    from xhs_platform.workbench.auth import install_guard
    app.state.monitor_schedule_hour = settings.monitor_schedule_hour
    app.state.monitor_data_root = settings.monitor_data_root
    app.state.monitor_access_state = settings.monitor_access_state
    app.state.catalog_preview = bool(settings.workbench_catalog_database_url)
    app.state.single_database = settings.workbench_database_mode == "single"
    app.state.catalog_category_id = settings.workbench_catalog_category_id
    app.state.workbench_entry_password_hash = settings.workbench_entry_password_hash
    app.state.workbench_secure_cookie = settings.workbench_secure_cookie
    app.state.workbench_preview_label = settings.workbench_preview_label
    install_guard(app, settings)
    app.include_router(workbench_router)
    from xhs_platform.workbench.manage_api import router as manage_router
    app.include_router(manage_router)

    def health():
        database = check_database(app.state.engine, settings.expected_database)
        report = HealthReport(
            service="xhs-selection-platform",
            api="ok",
            version=__version__,
            status=database.status,
            database=database,
        )
        payload = report.model_dump()
        if os.environ.get("XHS_RELEASE_SHA"):
            payload["release"] = os.environ["XHS_RELEASE_SHA"]
        return JSONResponse(payload, status_code=200 if report.status == "ok" else 503)

    app.add_api_route("/health", health, response_model=HealthReport, tags=["health"])
    app.add_api_route("/api/v1/health", health, response_model=HealthReport, tags=["health"])
    from fastapi.exceptions import RequestValidationError
    from sqlalchemy.exc import SQLAlchemyError

    from xhs_platform.contracts.core import CoreError
    from xhs_platform.tasks.api import router

    @app.exception_handler(CoreError)
    async def core_error(request, exc):
        code = 400 if exc.error.category == "validation" else 409
        if exc.error.category == "technical":
            code = 503
        return JSONResponse({"error": exc.json()}, status_code=code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        errors = exc.errors()
        unsupported = any("contract_version" in error.get("loc", ()) for error in errors)
        oversized = any(
            error.get("type") == "too_long"
            and any(field in error.get("loc", ()) for field in ("observations", "results"))
            or error.get("msg", "") == "Value error, Batch outside item or byte limits"
            for error in errors
        )
        code = (
            "CONTRACT_VERSION_UNSUPPORTED"
            if unsupported
            else "PAYLOAD_TOO_LARGE"
            if oversized
            else "INVALID_PAYLOAD"
        )
        payload = {
            "error": {
                "code": code,
                "category": "validation",
                "message": "Request validation failed",
                "retryable": False,
            }
        }
        if unsupported:
            payload["error"]["supported_versions"] = ["1.0"]
        return JSONResponse(payload, status_code=413 if oversized else 400)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        return JSONResponse(
            {
                "error": {
                    "code": "DB_UNAVAILABLE",
                    "category": "technical",
                    "message": "Database operation failed",
                    "retryable": True,
                }
            },
            status_code=503,
        )

    from xhs_platform.batch_api import router as batch_router
    from xhs_platform.catalog.api import router as catalog_router

    app.include_router(catalog_router)
    from xhs_platform.mobile.notes.query import router as note_router
    app.include_router(note_router)
    from xhs_platform.mobile.comments.api import router as comment_router
    app.include_router(comment_router)
    from xhs_platform.keywords.api import router as keyword_router

    app.include_router(keyword_router)
    from xhs_platform.mobile.shops.api import router as shop_collection_router

    app.include_router(shop_collection_router)
    app.include_router(batch_router)
    app.include_router(router)
    from xhs_platform.monitoring.api import router as monitor_router
    from xhs_platform.monitoring.rankings import ranking
    from xhs_platform.monitoring.versions import active_version
    from xhs_platform.web_query.api import install
    from xhs_platform.web_query.c3 import ranking_router
    from xhs_platform.web_query.monitor_api import install as install_monitor_web
    from xhs_platform.web_query.runtime import read_bindings_file

    app.include_router(monitor_router)
    app.include_router(ranking_router(ranking, calculation_version=active_version))
    install(
        app,
        bindings=read_bindings_file(os.environ.get("XHS_WEB_RUNTIME_BINDINGS_FILE")),
        host_id=os.environ.get("XHS_WEB_HOST_ID"),
    )
    install_monitor_web(app)
    app.state.monitor_data_root = settings.monitor_data_root.resolve()
    from xhs_platform.reports.registry.api import create_router as report_router

    app.include_router(
        report_router(
            lambda: app.state.engine,
            Path(os.environ.get("XHS_REPORT_ROOT", "data/reports")).resolve(),
            settings.expected_database,
        )
    )
    return app


def port_number(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Port must be an integer from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port must be an integer from 1 to 65535")
    return port


def main():
    parser = argparse.ArgumentParser(description="Local XHS API with PostgreSQL health")
    parser.add_argument("--port", type=port_number, help="Override API port (loopback only)")
    args = parser.parse_args()
    try:
        settings = load_settings()
    except ValueError:
        parser.exit(2, "Invalid XHS configuration; verify the local environment file.\n")
    uvicorn.run(
        create_app(settings),
        host=settings.api_host,
        port=args.port if args.port is not None else settings.api_port,
    )
