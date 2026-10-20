"""C1 catalog and immutable collection facts."""

from alembic import op

from xhs_platform.db.catalog_schema import CATALOG_TABLES

revision = "0001_catalog"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    for table in CATALOG_TABLES:
        table.create(op.get_bind())


def downgrade():
    for table in reversed(CATALOG_TABLES):
        table.drop(op.get_bind())
