"""the purchase_expense table, to the core books rules

Revision ID: expenses_0001
Revises: (base of the expenses branch)
Data class: schema

The base of the expenses plugin's branch: its own base, no depends_on; the
engine checks that the books' core revision is at or after the manifest's.
Composite company keys on every reference, the amount at the currency's
scale and positive, the number unique per company. An expense is paid from
birth: no status column. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'expenses_0001'
down_revision = None
branch_labels = ('expenses',)
depends_on = None
creates = ('purchase_expense',)


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table('purchase_expense',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('spent_on', sa.Date(), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('paid_from_id', sa.String(length=36), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_purchase_expense_account'),
        sa.ForeignKeyConstraint(['company_id', 'paid_from_id'], ['account.company_id', 'account.id'],
                                name='fk_purchase_expense_paid_from'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_expense_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_purchase_expense_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_purchase_expense_number'),
        sa.UniqueConstraint('operation_key', name='uq_purchase_expense_operation_key'),
        *_amount('purchase_expense', 'amount', 'positive'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
