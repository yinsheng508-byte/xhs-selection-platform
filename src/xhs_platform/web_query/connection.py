from contextlib import ExitStack

from fastapi import Request
from sqlalchemy import text


def read_connection(request: Request):
    path = request.url.path
    catalog = getattr(request.app.state, "catalog_engine", None)
    single = getattr(request.app.state, "single_database", False)
    scoped = (
        path.startswith("/api/v1/monitoring/")
        or path == "/api/v1/product-categories"
        or path == "/api/v1/workbench/overview"
        or path == "/api/v1/dashboard/overview"
    )
    use_catalog = catalog is not None and scoped
    engine = catalog if use_catalog else request.app.state.engine
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        conn.begin(),
    ):
        conn.execute(text("SET TRANSACTION READ ONLY"))
        # These bounded HTTP reads cannot amortize PostgreSQL JIT compilation.
        # Keep this local to the read transaction and retain the query timeout.
        conn.execute(text("SET LOCAL jit = off"))
        conn.info["include_collected"] = use_catalog or single and scoped
        conn.info["catalog_category_id"] = (
            request.app.state.catalog_category_id if use_catalog or single and scoped else None
        )
        try:
            with ExitStack() as stack:
                account = getattr(request.state, "workbench_user", None)
                if account:
                    primary = conn
                    if use_catalog:
                        primary = stack.enter_context(
                            request.app.state.engine.connect().execution_options(
                                isolation_level="REPEATABLE READ"
                            )
                        )
                        stack.enter_context(primary.begin())
                        primary.execute(text("SET TRANSACTION READ ONLY"))
                        primary.execute(text("SET LOCAL jit = off"))
                    conn.info["workbench_visibility"] = {
                        "account": account,
                        "primary": primary,
                        "catalog": use_catalog,
                        "single": single,
                        "members": {},
                        "bases": {},
                    }
                yield conn
        finally:
            conn.info.pop("workbench_visibility", None)
            conn.info.pop("include_collected", None)
            conn.info.pop("catalog_category_id", None)
