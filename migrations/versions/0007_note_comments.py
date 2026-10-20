"""Add note comment projections and task-scoped coverage plans."""

from alembic import op

from xhs_platform.mobile.comments.schema import comments, targets

revision = "0007_note_comments"
down_revision = "0006_notes_shop_keywords"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    comments.create(bind)
    targets.create(bind)


def downgrade():
    bind = op.get_bind()
    targets.drop(bind)
    comments.drop(bind)
