"""how a pair was made, what a closing counts, lines that came twice, old items, lines set against each other

Revision ID: bank_0005
Revises: bank_0004
Create Date: 2026-12-24
Data class: schema

PostgreSQL only (file books take the new model by their rebuild). What it changes, every new column empty:
- `bank_line_link.pair_kind`: equal, group, far, named, part or entry. Empty: a pair of the rule before.
- `bank_reconcile_run.start_day`, `start_at`: books lines up to that day, entered before that time, count as
  seen. `lines_to`: bank lines that came in after that time do not count for the closing. Empty `lines_to`:
  a closing of the rule before.
- `bank_statement_line.added_at`: when the line came in (empty: the time of its statement), and
  `same_as_line_id`: the line it repeats (empty: its own line).
- `bank_old_item`: a check from before the start, or a books line that was not at the bank on the start day.
- `bank_set_against`: two books lines that a person set against each other.
Old rows keep every value: no row changes, and empty means the rule before. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = 'bank_0005'
down_revision = 'bank_0004'
branch_labels = None
depends_on = None
creates = ('bank_old_item', 'bank_set_against')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column('bank_line_link', sa.Column('pair_kind', sa.String(length=8), nullable=True))
    op.create_check_constraint('ck_bank_line_link_pair_kind', 'bank_line_link',
                               "pair_kind in ('equal','group','far','named','part','entry')")
    op.add_column('bank_reconcile_run', sa.Column('start_day', sa.Date(), nullable=True))
    op.add_column('bank_reconcile_run', sa.Column('start_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('bank_reconcile_run', sa.Column('lines_to', sa.DateTime(timezone=True), nullable=True))
    op.add_column('bank_statement_line', sa.Column('added_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('bank_statement_line', sa.Column('same_as_line_id', sa.String(length=36), nullable=True))
    op.create_foreign_key('fk_bank_statement_line_same_as', 'bank_statement_line', 'bank_statement_line',
                          ['company_id', 'same_as_line_id'], ['company_id', 'id'])
    op.create_table(
        'bank_old_item',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('number', sa.Text(), nullable=True),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('posting_id', sa.String(length=36), nullable=True),
        sa.Column('books_line_no', sa.Integer(), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_bank_old_item_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_old_item_company_id'),
        sa.UniqueConstraint('operation_key', name='uq_bank_old_item_operation_key'),
        sa.CheckConstraint('(posting_id IS NULL) = (books_line_no IS NULL)', name='ck_bank_old_item_books_line'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_bank_old_item_amount_scale'),
    )
    op.create_table(
        'bank_set_against',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('posting_id_a', sa.String(length=36), nullable=False),
        sa.Column('books_line_no_a', sa.Integer(), nullable=False),
        sa.Column('posting_id_b', sa.String(length=36), nullable=False),
        sa.Column('books_line_no_b', sa.Integer(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_bank_set_against_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_set_against_company_id'),
        sa.UniqueConstraint('company_id', 'posting_id_a', 'books_line_no_a', name='uq_bank_set_against_a'),
        sa.UniqueConstraint('company_id', 'posting_id_b', 'books_line_no_b', name='uq_bank_set_against_b'),
        sa.UniqueConstraint('operation_key', name='uq_bank_set_against_operation_key'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
