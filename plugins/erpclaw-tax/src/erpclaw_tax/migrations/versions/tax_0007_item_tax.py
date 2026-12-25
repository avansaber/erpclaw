"""the tax an item holds for sales, and the normal tax of the books

Revision ID: tax_0007
Revises: tax_0006
Create Date: 2026-12-24
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes: one new table, `tax_item`. A row holds the tax of
one item for one side (`sale`, and `purchase` later) as a list of pairs, a held tax and the id of its other form;
the empty list means "no tax". A row with no item is the normal tax of the books. One row for each company, item
and side. An empty item is not equal to another empty one in a unique key, so the row of the books has its own
partial unique index on (company, side).
No backfill: no row of any other table changes, and no item holds a tax until the owner sets one.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tax_0007'
down_revision = 'tax_0006'
branch_labels = None
depends_on = None
creates = ('tax_item',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table('tax_item',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=True),
        sa.Column('side', sa.String(length=8), nullable=False),
        sa.Column('taxes', sa.Text(), nullable=False),
        sa.Column('set_on', sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id'], name='fk_tax_item_company'),
        sa.ForeignKeyConstraint(['company_id', 'item_id'], ['item.company_id', 'item.id'], name='fk_tax_item_item'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tax_item_company_id'),
        sa.UniqueConstraint('company_id', 'item_id', 'side', name='uq_tax_item_item_side'),
        sa.CheckConstraint("side in ('sale','purchase')", name='ck_tax_item_side'),
    )
    op.create_index('uq_tax_item_books_side', 'tax_item', ['company_id', 'side'], unique=True,
                    postgresql_where=sa.text('item_id IS NULL'))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
