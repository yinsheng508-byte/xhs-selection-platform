from alembic import context
from sqlalchemy import text

from xhs_platform.core.config import load_settings
from xhs_platform.db.connection import make_engine
from xhs_platform.db.models import metadata

settings = load_settings()
engine = make_engine(settings)
with engine.connect() as connection:
    if connection.scalar(text("SELECT current_database()")) != settings.expected_database:
        raise RuntimeError("Migration database identity mismatch")
    connection.commit()
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
