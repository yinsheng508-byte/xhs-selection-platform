"""Add optional product categories without changing catalog or monitoring facts."""

from alembic import op

from xhs_platform.categories.schema import goods_categories, product_categories

revision = "0008_product_categories"
down_revision = "0007_note_comments"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    product_categories.create(bind)
    goods_categories.create(bind)


def downgrade():
    bind = op.get_bind()
    goods_categories.drop(bind)
    product_categories.drop(bind)
