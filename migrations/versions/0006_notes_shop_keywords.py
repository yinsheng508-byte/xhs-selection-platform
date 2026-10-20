"""Add note-to-goods relations and reusable keyword roots."""

from alembic import op

from xhs_platform.keywords.schema import keyword_roots
from xhs_platform.mobile.notes.schema import note_goods_relations

revision = "0006_notes_shop_keywords"
down_revision = "0005_analysis_reports"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    keyword_roots.create(bind)
    note_goods_relations.create(bind)


def downgrade():
    bind = op.get_bind()
    note_goods_relations.drop(bind)
    keyword_roots.drop(bind)
