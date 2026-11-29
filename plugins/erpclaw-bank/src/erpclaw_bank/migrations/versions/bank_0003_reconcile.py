"""reconcile links and checkpoint runs

Revision ID: bank_0003
Revises: bank_0002
Create Date: 2026-11-17
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `bank_line_link`: one allocation of a statement line to a books line
  (the statement line, the posting plus books line number as values with no
  FK since ledger rows never change, the signed allocated amount and the
  clearance date when the allocation completes the books line). One row per
  (statement line, posting, books line): the same pair is never linked twice.
- `bank_reconcile_run`: one checkpoint per reconciled statement (the account,
  the statement, the statement date, the signed closing balance and
  difference, the operation key). One row per statement: a statement
  checkpoints once, only at zero difference.
Link and run money is signed, so its columns carry the currency's scale check
and no sign check. Both tables are insert-only. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = 'bank_0003'
down_revision = 'bank_0002'
branch_labels = None
depends_on = None
creates = ('bank_line_link', 'bank_reconcile_run')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'bank_line_link',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('statement_line_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('posting_id', sa.String(length=36), nullable=False),
        sa.Column('books_line_no', sa.Integer(), nullable=False),
        sa.Column('allocated_amount', sa.String(length=40), nullable=False),
        sa.Column('clearance_date', sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'statement_line_id'],
                                ['bank_statement_line.company_id', 'bank_statement_line.id'],
                                name='fk_bank_line_link_statement_line'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_line_link_company_id'),
        sa.UniqueConstraint('statement_line_id', 'posting_id', 'books_line_no',
                            name='uq_bank_line_link_allocation'),
        sa.CheckConstraint(scale_check('allocated_amount', 'currency'),
                           name='ck_bank_line_link_allocated_amount_scale'),
    )
    op.create_table(
        'bank_reconcile_run',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('statement_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('statement_date', sa.Date(), nullable=False),
        sa.Column('closing_balance', sa.String(length=40), nullable=False),
        sa.Column('difference', sa.String(length=40), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_bank_reconcile_run_account'),
        sa.ForeignKeyConstraint(['company_id', 'statement_id'],
                                ['bank_statement.company_id', 'bank_statement.id'],
                                name='fk_bank_reconcile_run_statement'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_reconcile_run_company_id'),
        sa.UniqueConstraint('statement_id', name='uq_bank_reconcile_run_statement'),
        sa.UniqueConstraint('operation_key', name='uq_bank_reconcile_run_operation_key'),
        sa.CheckConstraint(scale_check('closing_balance', 'currency'),
                           name='ck_bank_reconcile_run_closing_balance_scale'),
        sa.CheckConstraint(scale_check('difference', 'currency'),
                           name='ck_bank_reconcile_run_difference_scale'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
