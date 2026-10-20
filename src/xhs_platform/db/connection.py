from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from xhs_platform.core.config import Settings
from xhs_platform.core.health import DatabaseHealth


def make_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=1,
        pool_timeout=3,
        connect_args={"connect_timeout": 3, "options": "-c statement_timeout=3000"},
    )


def check_database(engine: Engine, expected_database: str) -> DatabaseHealth:
    try:
        with engine.connect() as connection:
            database, role, result = connection.execute(
                text("SELECT current_database(), current_user, 1")
            ).one()
        if database != expected_database or result != 1:
            return DatabaseHealth(status="error", code="DB_IDENTITY_MISMATCH")
        return DatabaseHealth(status="ok", database=database, role=role)
    except SQLAlchemyError:
        return DatabaseHealth(status="error", code="DB_UNAVAILABLE")
