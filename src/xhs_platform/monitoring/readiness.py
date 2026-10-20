"""Reject mismatched database or package schema before scheduling/fetching."""

from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text


def verify_database(engine, expected):
    config = Path(__file__).resolve().parents[3] / "alembic.ini"
    required = set(ScriptDirectory.from_config(Config(str(config))).get_heads())
    with engine.connect() as conn:
        actual = conn.scalar(text("SELECT current_database()"))
        if not expected or actual != expected or actual.startswith("xhs_ppt_products_10000_r2_"):
            raise RuntimeError("Monitoring database identity mismatch")
        if set(MigrationContext.configure(conn).get_current_heads()) != required:
            raise RuntimeError("Monitoring schema does not match this release; migrate before starting")
