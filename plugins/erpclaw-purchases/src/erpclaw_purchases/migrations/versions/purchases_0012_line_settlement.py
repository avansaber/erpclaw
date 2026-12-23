"""The closing rows of an order line: what was still open on it when all its goods were billed.

Revision ID: purchases_0012
Revises: purchases_0011
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- One new table, `purchase_line_settlement`: the order line (a company key),
  the document that made the row (its type and id), the signed amount (never
  zero; above zero the received not billed account was debited), the
  currency, the posting date, and the row it turns back, if any (unique, so a
  row is turned back once at most).
- The new table refuses update and delete, and no truncate.
Old books get no rows: nothing is posted by the update.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = 'purchases_0012'
down_revision = 'purchases_0011'
branch_labels = None
depends_on = None
creates = ('purchase_line_settlement',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'purchase_line_settlement',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('order_line_id', sa.String(length=36), nullable=False),
        sa.Column('source_type', sa.String(length=40), nullable=False),
        sa.Column('source_id', sa.String(length=36), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('reverses_id', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'order_line_id'],
                                ['purchase_order_line.company_id', 'purchase_order_line.id'],
                                name='fk_purchase_line_settlement_order_line'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_line_settlement_company_id'),
        sa.UniqueConstraint('reverses_id', name='uq_purchase_line_settlement_reverses'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_purchase_line_settlement_amount_scale'),
        sa.CheckConstraint("amount ~ '[1-9]'", name='ck_purchase_line_settlement_amount_not_zero'),
    )
    op.execute("CREATE TRIGGER purchase_line_settlement_no_change BEFORE UPDATE OR DELETE "
               "ON purchase_line_settlement FOR EACH ROW EXECUTE FUNCTION erpclaw_purchases_refuse()")
    op.execute("CREATE TRIGGER purchase_line_settlement_no_truncate BEFORE TRUNCATE ON purchase_line_settlement "
               "FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_purchases_refuse()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
