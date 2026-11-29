"""Write off an invoice nobody will pay: a new status and its table.

Revision ID: sales_0006
Revises: sales_0005
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_write_off`: one row per write-off (its invoice, amount, the
  expense account number debited, reason and posting date). Append-only,
  like an allocation.
- An invoice may be `written_off`. Its outstanding is nothing.
- The invoice trigger's transitions gain submitted and partly paid to
  `written_off`; its outstanding rule becomes the total less the
  allocations of payments still standing, less its credit notes, less its
  posted discounts, and less its write-offs (keeping the discount subtraction:
  without it a part write-off fails at the database).
Existing invoices keep their statuses and outstanding: none has a write-off.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'sales_0006'
down_revision = 'sales_0005'
branch_labels = None
depends_on = None
creates = ('sales_write_off',)

INVOICE_STATUSES = "status in ('draft','submitted','partly_paid','paid','credited','written_off','cancelled')"
# As sales_0005 made them, with the two discount columns (fixed once submitted, like the total).
INVOICE_FIXED = ("number", "customer_id", "posting_date", "due_date", "currency", "total", "discount_percent",
                 "discount_amount", "operation_key", "submit_operation_key", "created_at")
OPEN = "('submitted', 'partly_paid', 'paid', 'credited')"
OUTSTANDING_OPEN = "('submitted', 'partly_paid', 'paid', 'credited', 'written_off')"
LIVE = ("COALESCE((SELECT sum(a.amount::numeric) FROM sales_payment_allocation a JOIN sales_payment p "
        "ON p.company_id = a.company_id AND p.id = a.payment_id WHERE a.company_id = NEW.company_id "
        "AND a.invoice_id = NEW.id AND p.status = 'submitted'), 0)")
CREDITS = ("COALESCE((SELECT sum(c.total::numeric) FROM sales_credit_note c WHERE c.company_id = NEW.company_id "
           "AND c.invoice_id = NEW.id), 0)")
DISCOUNTS = ("COALESCE((SELECT sum(d.amount::numeric) FROM sales_invoice_discount d "
             "WHERE d.company_id = NEW.company_id AND d.invoice_id = NEW.id), 0)")
WRITEOFFS = ("COALESCE((SELECT sum(w.amount::numeric) FROM sales_write_off w "
             "WHERE w.company_id = NEW.company_id AND w.invoice_id = NEW.id), 0)")


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.drop_constraint('ck_inv_status', 'sales_invoice', type_='check')
    op.create_check_constraint('ck_inv_status', 'sales_invoice', INVOICE_STATUSES)
    op.create_check_constraint('ck_sales_invoice_written_off_owes_nothing', 'sales_invoice',
                               "status <> 'written_off' OR outstanding::numeric = 0")
    op.create_table('sales_write_off',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('account', sa.String(length=20), nullable=False),
        sa.Column('reason', sa.String(length=140), nullable=True),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'invoice_id', 'currency'],
                                ['sales_invoice.company_id', 'sales_invoice.id', 'sales_invoice.currency'],
                                name='fk_sales_write_off_invoice'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_write_off_company_id'),
        sa.UniqueConstraint('operation_key', name='uq_sales_write_off_operation_key'),
        sa.CheckConstraint(scale_check('amount', 'currency'),
                           name='ck_sales_write_off_amount_scale'),
        sa.CheckConstraint(sign_check('amount', 'positive'), name='ck_sales_write_off_amount_sign'))
    op.execute('CREATE TRIGGER sales_write_off_no_change BEFORE UPDATE OR DELETE ON sales_write_off '
               'FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute('CREATE TRIGGER sales_write_off_no_truncate BEFORE TRUNCATE ON sales_write_off '
               'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')
    # SECURITY DEFINER with the books' schema pinned, as sales_0002: the invoice rule reads payments, credit
    # notes, discounts, write-offs and postings the runtime role may not read in full, and no session's
    # temporary table can stand in for them.
    path = f"SET search_path = {schema}, pg_temp"
    transitions = ("NEW.status = OLD.status OR (OLD.status = 'draft' AND NEW.status IN ('submitted', 'cancelled')) "
                   f"OR (OLD.status IN {OPEN} AND NEW.status IN {OPEN}) "
                   "OR (OLD.status IN ('submitted', 'partly_paid') AND NEW.status = 'written_off') "
                   "OR (OLD.status = 'submitted' AND NEW.status = 'cancelled')")
    op.execute(f"""CREATE OR REPLACE FUNCTION erpclaw_sales_invoice_update() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER {path}
AS $$ BEGIN
  IF NOT ({transitions}) OR {_changed(('id', 'company_id'))}
     OR (OLD.status <> 'draft' AND ({_changed(INVOICE_FIXED)}))
     OR (OLD.cancel_operation_key IS NOT NULL AND NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key)
  THEN RAISE EXCEPTION 'sales_invoice: that change is refused once it is submitted; status only moves forward, except back among submitted, partly paid, paid and credited as payments and credits move, and from submitted or partly paid to written off, and never to a draft';
  END IF;
  IF NEW.status IN {OUTSTANDING_OPEN} AND NEW.outstanding::numeric <> NEW.total::numeric - {LIVE} - {CREDITS} - {DISCOUNTS} - {WRITEOFFS} THEN
    RAISE EXCEPTION 'sales_invoice: outstanding must be the total less the allocations of payments still standing, its credit notes, its discounts and its write-offs';
  END IF;
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND ({LIVE} <> 0 OR {CREDITS} <> 0 OR {DISCOUNTS} <> 0
     OR NOT EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
                    WHERE o.company_id = NEW.company_id AND o.voucher_type = 'sales_invoice' AND o.voucher_id = NEW.id)) THEN
    RAISE EXCEPTION 'sales_invoice: a submitted invoice is cancelled only with no payment, credit note or discount standing and its posting reversed';
  END IF;
  RETURN NEW;
END $$""")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
