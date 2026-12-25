"""The owner's answer about the earlier books.

Revision ID: 0051
Revises: 0050
Data class: schema

What it changes:
- `earlier_books`: one row for each answer to "did your earlier books count money on the day it came in or went
  out?": the company, the answer's place in order, the basis (cash or accrual), the income and cost accounts that old
  invoices and old bills count on, the cost account of old wages (may be empty), who answered, on which day, when,
  and by which card. Rows are only added: the newest counts and the older rows stay as the record.
- `earlier_books_item`: for each old invoice, old customer balance, old bill or old supplier balance that an answer
  says something about, the sales tax inside it and whether it is left out. No table means no answer.
No row of any other table changes. Its downgrade drops the two tables; it refuses while an answer stands, so no
answer is lost without a word.
"""
from alembic import op
import sqlalchemy as sa
from erpclaw_core.db import scale_check, sign_check

revision = '0051'
down_revision = '0050'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'earlier_books',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('company_id', sa.String(36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('basis', sa.String(10), nullable=False),
        sa.Column('income_account_id', sa.String(36), nullable=True),
        sa.Column('cost_account_id', sa.String(36), nullable=True),
        sa.Column('wage_account_id', sa.String(36), nullable=True),
        sa.Column('answered_by', sa.String(100), nullable=False),
        sa.Column('answered_on', sa.Date(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('card_key', sa.String(36), nullable=False),
        sa.ForeignKeyConstraint(['company_id', 'income_account_id'], ['account.company_id', 'account.id'],
                                name='fk_earlier_books_income'),
        sa.ForeignKeyConstraint(['company_id', 'cost_account_id'], ['account.company_id', 'account.id'],
                                name='fk_earlier_books_cost'),
        sa.ForeignKeyConstraint(['company_id', 'wage_account_id'], ['account.company_id', 'account.id'],
                                name='fk_earlier_books_wage'),
        sa.UniqueConstraint('company_id', 'id', name='uq_earlier_books_company_id'),
        sa.UniqueConstraint('company_id', 'seq', name='uq_earlier_books_seq'),
        sa.CheckConstraint("basis in ('cash','accrual')", name='ck_earlier_books_basis'),
        sa.CheckConstraint('seq > 0', name='ck_earlier_books_seq'),
        sa.CheckConstraint("(basis = 'cash' and income_account_id is not null and cost_account_id is not null) "
                           "or (basis = 'accrual' and income_account_id is null and cost_account_id is null "
                           "and wage_account_id is null)", name='ck_earlier_books_accounts'))
    op.create_table(
        'earlier_books_item',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('company_id', sa.String(36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('answer_id', sa.String(36), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('item_id', sa.String(36), nullable=False),
        sa.Column('currency', sa.String(3), sa.ForeignKey('currency.code'), nullable=False),
        sa.Column('tax', sa.String(40), nullable=False),
        sa.Column('left_out', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['company_id', 'answer_id'], ['earlier_books.company_id', 'earlier_books.id'],
                                name='fk_earlier_books_item_answer'),
        sa.UniqueConstraint('company_id', 'answer_id', 'kind', 'item_id', name='uq_earlier_books_item'),
        sa.CheckConstraint("kind in ('invoice','customer_balance','bill','supplier_balance')",
                           name='ck_earlier_books_item_kind'),
        sa.CheckConstraint(scale_check('tax', 'currency'), name='ck_earlier_books_item_tax_scale'),
        sa.CheckConstraint(sign_check('tax', 'not_negative'), name='ck_earlier_books_item_tax_sign'),
        sa.CheckConstraint('tax::numeric > 0 or left_out', name='ck_earlier_books_item_says_something'),
        sa.CheckConstraint("not left_out or kind in ('bill','supplier_balance')",
                           name='ck_earlier_books_item_left_out'))


def downgrade() -> None:
    # Refused while an answer stands (it would be lost); a Python guard, as the core revisions read with
    # op.get_bind(): the migration lint leaves a downgrade's refusal out by design.
    if op.get_bind().execute(sa.text("SELECT 1 FROM earlier_books LIMIT 1")).first() is not None:
        raise RuntimeError("an answer about the earlier books stands; this downgrade would lose it")
    op.drop_table('earlier_books_item')
    op.drop_table('earlier_books')
