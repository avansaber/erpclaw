"""the revaluation run and its lines

Revision ID: currency_0002
Revises: currency_0001
Data class: schema

One run row per revaluation card (its RV number, its date, the day its
reversal is dated, and the two postings) and one row per revalued group
(account, party and currency: the foreign balance, the books balance before,
the closing rate, the books balance after, the difference and both postings).
Signed amounts are debit less credit. Both tables are insert-only at run time.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate8_check

revision = 'currency_0002'
down_revision = 'currency_0001'
branch_labels = None
depends_on = None
creates = ('currency_revaluation_run', 'currency_revaluation_line')


def upgrade() -> None:
    op.create_table('currency_revaluation_run',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=40), nullable=False),
        sa.Column('as_of', sa.Date(), nullable=False),
        sa.Column('reversal_date', sa.Date(), nullable=False),
        sa.Column('posting_id', sa.String(length=36), nullable=False),
        sa.Column('reversal_posting_id', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.UniqueConstraint('company_id', 'id', name='uq_currency_revaluation_run_company_id'),
        sa.UniqueConstraint('company_id', 'number', name='uq_currency_revaluation_run_number'),
        sa.ForeignKeyConstraint(['company_id', 'posting_id'], ['posting.company_id', 'posting.id'],
                                name='fk_currency_revaluation_run_posting'),
        sa.ForeignKeyConstraint(['company_id', 'reversal_posting_id'], ['posting.company_id', 'posting.id'],
                                name='fk_currency_revaluation_run_reversal'),
        sa.CheckConstraint('reversal_date > as_of', name='ck_currency_revaluation_run_dates'),
    )
    op.create_table('currency_revaluation_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('party_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('foreign_balance', sa.String(length=40), nullable=False),
        sa.Column('old_books', sa.String(length=40), nullable=False),
        sa.Column('closing_rate', sa.String(length=40), nullable=False),
        sa.Column('new_books', sa.String(length=40), nullable=False),
        sa.Column('difference', sa.String(length=40), nullable=False),
        sa.Column('posting_id', sa.String(length=36), nullable=False),
        sa.Column('reversal_posting_id', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.UniqueConstraint('run_id', 'line_no', name='uq_currency_revaluation_line_no'),
        sa.UniqueConstraint('run_id', 'account_id', 'party_id', 'currency',
                            name='uq_currency_revaluation_line_group'),
        sa.ForeignKeyConstraint(['company_id', 'run_id'],
                                ['currency_revaluation_run.company_id', 'currency_revaluation_run.id'],
                                name='fk_currency_revaluation_line_run'),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_currency_revaluation_line_account'),
        sa.ForeignKeyConstraint(['company_id', 'party_id'], ['party.company_id', 'party.id'],
                                name='fk_currency_revaluation_line_party'),
        sa.ForeignKeyConstraint(['company_id', 'posting_id'], ['posting.company_id', 'posting.id'],
                                name='fk_currency_revaluation_line_posting'),
        sa.ForeignKeyConstraint(['company_id', 'reversal_posting_id'], ['posting.company_id', 'posting.id'],
                                name='fk_currency_revaluation_line_reversal'),
        sa.CheckConstraint('line_no > 0', name='ck_currency_revaluation_line_no'),
        sa.CheckConstraint(rate8_check('closing_rate'), name='ck_currency_revaluation_line_rate'),
        sa.CheckConstraint('difference::numeric <> 0', name='ck_currency_revaluation_line_difference'),
    )


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
