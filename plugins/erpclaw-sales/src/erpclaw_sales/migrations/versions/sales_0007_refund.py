"""Send money back to a customer from unallocated payment credit.

Revision ID: sales_0007
Revises: sales_0006
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_refund`: one row per refund (its number REF-{FY}-{seq}, customer,
  bank account, amount, method, reference and posting date). Append-only,
  like a payment.
- `sales_refund_allocation`: one row per payment the refund consumes, oldest
  first. Append-only, like an allocation.
- The payment trigger's frozen list drops `unallocated`, so a refund can
  decrement it under the chain-head lock with a conditional update. Every
  other payment rule stays as sales_0002 made it.
Existing payments keep their statuses and unallocated: none has a refund.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'sales_0007'
down_revision = 'sales_0006'
branch_labels = None
depends_on = None
creates = ('sales_refund', 'sales_refund_allocation')

# As sales_0002 made it, without `unallocated`: a refund decrements the credit
# left on a submitted payment, and the frozen list would refuse every refund.
PAYMENT_FIXED = ("number", "customer_id", "posting_date", "currency", "amount", "method",
                 "reference", "operation_key", "created_at")


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def _reversed(voucher_type: str) -> str:
    return ("EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            "AND r.reverses_posting_id = o.id WHERE o.company_id = NEW.company_id "
            f"AND o.voucher_type = '{voucher_type}' AND o.voucher_id = NEW.id)")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.create_table('sales_refund',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('bank_account_id', sa.String(length=36), nullable=False),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('method', sa.String(length=60), nullable=True),
        sa.Column('reference', sa.Text(), nullable=True),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_sales_refund_customer'),
        sa.ForeignKeyConstraint(['company_id', 'bank_account_id'], ['account.company_id', 'account.id'],
                                name='fk_sales_refund_bank'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_refund_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_sales_refund_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_sales_refund_number'),
        sa.UniqueConstraint('operation_key', name='uq_sales_refund_operation_key'),
        sa.CheckConstraint("status in ('submitted','cancelled')", name='ck_refund_status'),
        sa.CheckConstraint(scale_check('amount', 'currency'),
                           name='ck_sales_refund_amount_scale'),
        sa.CheckConstraint(sign_check('amount', 'positive'), name='ck_sales_refund_amount_sign'))
    op.create_table('sales_refund_allocation',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('refund_id', sa.String(length=36), nullable=False),
        sa.Column('payment_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'refund_id', 'currency'],
                                ['sales_refund.company_id', 'sales_refund.id', 'sales_refund.currency'],
                                name='fk_sales_refund_allocation_refund'),
        sa.ForeignKeyConstraint(['company_id', 'payment_id', 'currency'],
                                ['sales_payment.company_id', 'sales_payment.id', 'sales_payment.currency'],
                                name='fk_sales_refund_allocation_payment'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_refund_allocation_company_id'),
        sa.UniqueConstraint('refund_id', 'payment_id', name='uq_sales_refund_allocation_item'),
        sa.CheckConstraint(scale_check('amount', 'currency'),
                           name='ck_sales_refund_allocation_amount_scale'),
        sa.CheckConstraint(sign_check('amount', 'positive'), name='ck_sales_refund_allocation_amount_sign'))
    for table in ('sales_refund', 'sales_refund_allocation'):
        op.execute(f'CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} '
                   'FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
        op.execute(f'CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} '
                   'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')
    # SECURITY DEFINER with the books' schema pinned, as sales_0002: the rule
    # reads postings the runtime role may not read in full, and no session's
    # temporary table can stand in for them.
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(f"""CREATE OR REPLACE FUNCTION erpclaw_sales_payment_update() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER {path}
AS $$ BEGIN
  IF NOT (NEW.status = OLD.status OR (OLD.status = 'submitted' AND NEW.status = 'cancelled'))
     OR {_changed(('id', 'company_id') + PAYMENT_FIXED)}
     OR (NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key AND NEW.status = OLD.status)
  THEN RAISE EXCEPTION 'sales_payment: that change is refused, and status only moves forward';
  END IF;
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND NOT {_reversed('sales_payment')} THEN
    RAISE EXCEPTION 'sales_payment: a payment is marked reversed only once its posting is reversed';
  END IF;
  RETURN NEW;
END $$""")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
