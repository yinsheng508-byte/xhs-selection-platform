"""Add the local Skill report registry after the monitoring schema."""

from alembic import op

from xhs_platform.reports.registry.schema import analysis_reports

revision = "0005_analysis_reports"
down_revision = "0004_monitoring"
branch_labels = None
depends_on = None


def upgrade():
    analysis_reports.create(op.get_bind())


def downgrade():
    analysis_reports.drop(op.get_bind())
