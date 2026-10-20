"""Learner display names and private monitoring membership."""

from alembic import op

from xhs_platform.workbench.schema import PERSONAL_TABLES

revision = "0010_personal_monitors"
down_revision = "0009_workbench"
branch_labels = None
depends_on = None


def upgrade():
    for table in PERSONAL_TABLES:
        table.create(op.get_bind())


def downgrade():
    for table in reversed(PERSONAL_TABLES):
        table.drop(op.get_bind())
