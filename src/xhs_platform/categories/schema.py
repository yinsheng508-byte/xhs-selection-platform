"""Optional product classification metadata, installed by Alembic 0008."""

from sqlalchemy import Column, ForeignKey, Index, Table
from sqlalchemy.dialects.postgresql import UUID
from xhs_platform.db.catalog_schema import c, dt, metadata

product_categories = Table(
    "product_categories",
    metadata,
    c("id", UUID, primary_key=True),
    c("name", nullable=False),
    c("normalized_name", nullable=False, unique=True),
    dt("created_at", True, nullable=False),
)
goods_categories = Table(
    "goods_categories",
    metadata,
    Column("goods_id", ForeignKey("goods.goods_id", ondelete="CASCADE"), primary_key=True),
    Column("category_id", ForeignKey("product_categories.id", ondelete="CASCADE"), nullable=False),
    dt("updated_at", True, nullable=False),
    Index("ix_goods_categories_category", "category_id", "goods_id"),
)
