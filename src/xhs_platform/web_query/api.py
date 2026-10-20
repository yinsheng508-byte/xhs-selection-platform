"""Small installation hook for the existing Core app. Root registration is Integration-owned."""

import os
import socket

from fastapi import APIRouter, Depends, Request

from xhs_platform.web_query.connection import read_connection
from xhs_platform.web_query.runtime import RuntimePage, read_bindings_file, runtime_page

router = APIRouter(prefix="/api/v1/agents", tags=["web-runtime-read"])
READ = Depends(read_connection)


@router.get("/runtime-status", response_model=RuntimePage)
def runtime(request: Request, conn=READ):
    return runtime_page(conn, request.app.state.web_runtime_bindings, request.app.state.web_host_id)


def install(app, *, bindings=(), host_id=None):
    app.state.web_runtime_bindings = {str(b.agent_id): b for b in bindings}
    app.state.web_host_id = host_id or socket.gethostname()
    if not getattr(app.state, "web_runtime_installed", False):
        app.include_router(router)
        app.state.web_runtime_installed = True
    return app


def create_app():
    """Same Core factory + the candidate hook, for standalone candidate verification."""
    from xhs_platform.core.api import create_app as core_app

    return install(
        core_app(),
        bindings=read_bindings_file(os.environ.get("XHS_WEB_RUNTIME_BINDINGS_FILE")),
        host_id=os.environ.get("XHS_WEB_HOST_ID"),
    )
