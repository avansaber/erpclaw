"""Deposits asked on an open quote, and the deduction line that takes one off the final invoice.

Revision ID: sales_0021
Revises: sales_0020
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- New `sales_invoice_deposit` (id, company, deposit invoice, the quote it
  was asked on, the percent asked or none for an amount, created at), one
  row per deposit invoice, with an index on the company and the quote. The
  quote keeps no key: the quotes plugin owns its table. Insert only.
- `sales_invoice_line` gains `deposit_invoice_id` (nullable, a key to the
  deposit invoice in the same company). The rate and amount checks let a
  line that names a deposit invoice go below zero, and only such a line;
  every other line keeps its rule (above zero). No line so far names a
  deposit, so they all pass.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, sign_check

revision = 'sales_0021'
down_revision = 'sales_0020'
branch_labels = None
depends_on = None
creates = ('sales_invoice_deposit',)


def _deduction_or(plain: str, below_zero: str) -> str:
    return (f"(deposit_invoice_id IS NULL AND ({plain})) OR "
            f"(deposit_invoice_id IS NOT NULL AND ({below_zero}))")


RATE = _deduction_or(rate_check("rate"), "rate ~ '^-(0|[1-9][0-9]*)(\\.[0-9]{1,4})?$' AND rate ~ '[1-9]'")
AMOUNT_SIGN = _deduction_or(sign_check("amount", "positive"), "amount ~ '^-' AND amount ~ '[1-9]'")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'sales_invoice_deposit',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('estimate_id', sa.String(length=36), nullable=False),
        sa.Column('percent', sa.String(length=40), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'invoice_id'], ['sales_invoice.company_id', 'sales_invoice.id'],
                                name='fk_sales_invoice_deposit_invoice'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_invoice_deposit_company_id'),
        sa.UniqueConstraint('company_id', 'invoice_id', name='uq_sales_invoice_deposit_invoice'),
        sa.CheckConstraint(rate_check("percent"), name='ck_sales_invoice_deposit_percent_shape'),
        sa.CheckConstraint("percent::numeric < 100", name='ck_sales_invoice_deposit_percent_range'),
    )
    op.create_index('ix_sales_invoice_deposit_estimate', 'sales_invoice_deposit', ['company_id', 'estimate_id'])
    op.add_column("sales_invoice_line", sa.Column("deposit_invoice_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_sales_invoice_line_deposit_invoice", "sales_invoice_line", "sales_invoice",
                          ["company_id", "deposit_invoice_id"], ["company_id", "id"])
    op.drop_constraint("ck_sales_invoice_line_rate", "sales_invoice_line", type_="check")
    op.create_check_constraint("ck_sales_invoice_line_rate", "sales_invoice_line", RATE)
    op.drop_constraint("ck_sales_invoice_line_amount_sign", "sales_invoice_line", type_="check")
    op.create_check_constraint("ck_sales_invoice_line_amount_sign", "sales_invoice_line", AMOUNT_SIGN)


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
