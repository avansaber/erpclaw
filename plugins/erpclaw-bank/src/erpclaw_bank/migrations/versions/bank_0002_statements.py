"""draft bank statements with their lines

Revision ID: bank_0002
Revises: bank_0001
Create Date: 2026-11-17
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `bank_statement`: one imported file for one bank account (its name, format,
  statement date, balances, total, line count, file hash, draft status and
  operation key). One file hash per account: the same bytes are never imported
  twice into one account.
- `bank_statement_line`: the statement's lines in 1-based file order, each
  with its date, signed amount, description, number, reference and OFX info.
  No party matching on import: `party_id` stays null in 3.0.
Statement money is signed, so its columns carry the currency's scale check
and no sign check. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = 'bank_0002'
down_revision = 'bank_0001'
branch_labels = None
depends_on = None
creates = ('bank_statement', 'bank_statement_line')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'bank_statement',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('format', sa.String(length=3), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('statement_date', sa.Date(), nullable=False),
        sa.Column('start_balance', sa.String(length=40), nullable=True),
        sa.Column('end_balance', sa.String(length=40), nullable=True),
        sa.Column('total_amount', sa.String(length=40), nullable=False),
        sa.Column('line_count', sa.Integer(), nullable=False),
        sa.Column('file_sha256', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_bank_statement_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_statement_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_bank_statement_currency_key'),
        sa.UniqueConstraint('company_id', 'account_id', 'file_sha256', name='uq_bank_statement_file'),
        sa.UniqueConstraint('operation_key', name='uq_bank_statement_operation_key'),
        sa.CheckConstraint("format in ('csv','ofx','qbo')", name='ck_bank_statement_format'),
        sa.CheckConstraint("status in ('draft','reconciled','cancelled')", name='ck_bank_statement_status'),
        sa.CheckConstraint(scale_check('start_balance', 'currency'), name='ck_bank_statement_start_balance_scale'),
        sa.CheckConstraint(scale_check('end_balance', 'currency'), name='ck_bank_statement_end_balance_scale'),
        sa.CheckConstraint(scale_check('total_amount', 'currency'), name='ck_bank_statement_total_amount_scale'),
    )
    op.create_table(
        'bank_statement_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('statement_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('line_date', sa.Date(), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('number', sa.Text(), nullable=True),
        sa.Column('reference', sa.Text(), nullable=True),
        sa.Column('party_id', sa.String(length=36), nullable=True),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('ofx_info', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'statement_id', 'currency'],
                                ['bank_statement.company_id', 'bank_statement.id', 'bank_statement.currency'],
                                name='fk_bank_statement_line_statement'),
        sa.ForeignKeyConstraint(['company_id', 'party_id'], ['party.company_id', 'party.id'],
                                name='fk_bank_statement_line_party'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_statement_line_company_id'),
        sa.UniqueConstraint('statement_id', 'line_no', name='uq_bank_statement_line_no'),
        sa.CheckConstraint("status in ('unmatched','matched')", name='ck_bank_statement_line_status'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_bank_statement_line_amount_scale'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
