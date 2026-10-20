"""Personal favorites, independent of shared monitoring membership."""

from alembic import op

from xhs_platform.workbench.schema import favorites

revision = "0011_workbench_favorites"
down_revision = "0010_personal_monitors"
branch_labels = None
depends_on = None


def upgrade():
    favorites.create(op.get_bind())


def downgrade():
    favorites.drop(op.get_bind())
