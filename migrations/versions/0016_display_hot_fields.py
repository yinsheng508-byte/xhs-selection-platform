"""Typed list fields and separately stored compact trends."""
from alembic import op
from sqlalchemy import Column,Text,cast,select,text,update
from sqlalchemy.dialects.postgresql import JSONB
from xhs_platform.display.schema import items,HOT_COLUMNS
revision='0016_display_hot_fields'
down_revision='0015_display_editions'
branch_labels=None
depends_on=None

def upgrade():
    conn=op.get_bind()
    existing={r['name'] for r in __import__('sqlalchemy').inspect(conn).get_columns('display_items')}
    for col in HOT_COLUMNS+[items.c.trend]:
        if col.name not in existing:op.add_column('display_items',Column(col.name,col.type,nullable=True))
    # 0015 may already have been created from current metadata on a fresh install.
    assignments={c.name:items.c.payload[c.name] if isinstance(c.type,JSONB) else cast(items.c.payload[c.name].astext,c.type) for c in HOT_COLUMNS}
    assignments['trend']=__import__('sqlalchemy').func.coalesce(items.c.payload['trend'],cast(text("'[]'"),JSONB))
    conn.execute(update(items).values(**assignments))
    conn.execute(update(items).values(payload=items.c.payload.op('-')('trend')))
    op.alter_column('display_items','trend',nullable=False,server_default=text("'[]'::jsonb"))
    for index in items.indexes:index.create(conn,checkfirst=True)


def downgrade():raise RuntimeError('Retain frozen editions; use application rollback')
