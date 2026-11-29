"""Allocate customer payments to core opening receivables.

Revision ID: sales_0004
Revises: sales_0003
Data class: schema
"""
from alembic import op
import sqlalchemy as sa
from erpclaw_core.db import scale_check, sign_check

revision = 'sales_0004'
down_revision = 'sales_0003'
branch_labels = None
depends_on = None
creates = ('customer_opening_allocation',)


def upgrade() -> None:
    op.create_table('customer_opening_allocation',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('company_id', sa.String(36), nullable=False),
        sa.Column('payment_id', sa.String(36), nullable=False),
        sa.Column('receivable_id', sa.String(36), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False),
        sa.Column('amount', sa.String(40), nullable=False),
        sa.ForeignKeyConstraint(['company_id', 'payment_id', 'currency'],
            ['sales_payment.company_id', 'sales_payment.id', 'sales_payment.currency'], name='fk_opening_allocation_payment'),
        sa.ForeignKeyConstraint(['company_id', 'receivable_id', 'currency'],
            ['customer_opening_receivable.company_id', 'customer_opening_receivable.id', 'customer_opening_receivable.currency'], name='fk_opening_allocation_receivable'),
        sa.UniqueConstraint('payment_id', 'receivable_id', name='uq_opening_allocation_item'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_customer_opening_allocation_amount_scale'),
        sa.CheckConstraint(sign_check('amount', 'positive'), name='ck_customer_opening_allocation_amount_sign'))
    op.execute('CREATE TRIGGER opening_allocation_no_change BEFORE UPDATE OR DELETE ON customer_opening_allocation FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute('CREATE TRIGGER opening_allocation_no_truncate BEFORE TRUNCATE ON customer_opening_allocation FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
