"""The database refuses to cancel an invoice while a write-off stands.

Revision ID: sales_0010
Revises: sales_0009
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- The invoice trigger (`erpclaw_sales_invoice_update`) gains the write-off in
  its cancel guard: a submitted invoice is cancelled only with no payment,
  credit note, discount or write-off standing and its posting reversed. The
  code holds this rule already (`has_writeoffs`); the database did not.
- Every other invoice rule stays as sales_0006 made it: the transitions, the
  frozen columns, the cancel key, the outstanding rule (which already
  subtracts the write-offs), and the reversal check.
Downgrade restores the sales_0006 function. No write-off can be reversed yet
, so every write-off counts here.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0010'
down_revision = 'sales_0009'
branch_labels = None
depends_on = None
creates = ()  # a trigger rule only

# As sales_0006 made them, with the two discount columns (fixed once submitted, like the total).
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
TRANSITIONS = ("NEW.status = OLD.status OR (OLD.status = 'draft' AND NEW.status IN ('submitted', 'cancelled')) "
               f"OR (OLD.status IN {OPEN} AND NEW.status IN {OPEN}) "
               "OR (OLD.status IN ('submitted', 'partly_paid') AND NEW.status = 'written_off') "
               "OR (OLD.status = 'submitted' AND NEW.status = 'cancelled')")
REVERSED = ("NOT EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            "AND r.reverses_posting_id = o.id\n                    WHERE o.company_id = NEW.company_id "
            "AND o.voucher_type = 'sales_invoice' AND o.voucher_id = NEW.id)")
# The sales_0006 cancel guard and message, kept for the downgrade.
GUARD_0006 = f"({LIVE} <> 0 OR {CREDITS} <> 0 OR {DISCOUNTS} <> 0\n     OR {REVERSED})"
MESSAGE_0006 = ('sales_invoice: a submitted invoice is cancelled only with no payment, credit note or discount '
                'standing and its posting reversed')
GUARD = f"({LIVE} <> 0 OR {CREDITS} <> 0 OR {DISCOUNTS} <> 0 OR {WRITEOFFS} <> 0\n     OR {REVERSED})"
MESSAGE = ('sales_invoice: a submitted invoice is cancelled only with no payment, credit note, discount or '
           'write-off standing and its posting reversed')


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def _function(path: str, guard: str, message: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION erpclaw_sales_invoice_update() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER {path}
AS $$ BEGIN
  IF NOT ({TRANSITIONS}) OR {_changed(('id', 'company_id'))}
     OR (OLD.status <> 'draft' AND ({_changed(INVOICE_FIXED)}))
     OR (OLD.cancel_operation_key IS NOT NULL AND NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key)
  THEN RAISE EXCEPTION 'sales_invoice: that change is refused once it is submitted; status only moves forward, except back among submitted, partly paid, paid and credited as payments and credits move, and from submitted or partly paid to written off, and never to a draft';
  END IF;
  IF NEW.status IN {OUTSTANDING_OPEN} AND NEW.outstanding::numeric <> NEW.total::numeric - {LIVE} - {CREDITS} - {DISCOUNTS} - {WRITEOFFS} THEN
    RAISE EXCEPTION 'sales_invoice: outstanding must be the total less the allocations of payments still standing, its credit notes, its discounts and its write-offs';
  END IF;
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND {guard} THEN
    RAISE EXCEPTION '{message}';
  END IF;
  RETURN NEW;
END $$"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # SECURITY DEFINER with the books' schema pinned, as sales_0002: the invoice rule reads payments, credit
    # notes, discounts, write-offs and postings the runtime role may not read in full, and no session's
    # temporary table can stand in for them.
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(_function(path, GUARD, MESSAGE))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(_function(path, GUARD_0006, MESSAGE_0006))
