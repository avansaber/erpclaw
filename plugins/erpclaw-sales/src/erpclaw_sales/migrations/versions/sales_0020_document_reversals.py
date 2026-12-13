"""A credit note, a discount, a write-off or a refund can be undone by its reversal posting.

Revision ID: sales_0020
Revises: sales_0019
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- The invoice rule (`erpclaw_sales_invoice_update`) is rewritten from sales_0010's text. Its sums of credit
  notes, discounts and write-offs count only documents whose posting has no reversal posting, in the
  outstanding rule and in the cancel guard alike. A written-off invoice moves back to submitted or partly
  paid only when a write-off of it has its reversal posting written in this transaction. Every other line
  stays as sales_0010 made it.
- The payment rule (`erpclaw_sales_payment_update`) is rewritten from sales_0009's text. `unallocated` still
  only goes down and never below zero, except one raise: by exactly the amount a refund took from this
  payment, when that refund's reversal posting is written in this transaction. The same-transaction test is
  sales_0019's (`erpclaw_sales_full_id`), so it holds after the 32-bit id wraps.
- The receivable backstop (`erpclaw_receivable_source()`) is restated from sales_0018's list, which keeps
  every type it admits (the exchange revaluation's two among them), with the four reversal types added: a
  reversal posts to the receivable with the customer as its original did.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0020'
down_revision = 'sales_0019'
branch_labels = None
depends_on = None
creates = ()  # three functions only: two trigger rules and the receivable backstop

# As sales_0010 made them.
INVOICE_FIXED = ("number", "customer_id", "posting_date", "due_date", "currency", "total", "discount_percent",
                 "discount_amount", "operation_key", "submit_operation_key", "created_at")
OPEN = "('submitted', 'partly_paid', 'paid', 'credited')"
OUTSTANDING_OPEN = "('submitted', 'partly_paid', 'paid', 'credited', 'written_off')"
LIVE = ("COALESCE((SELECT sum(a.amount::numeric) FROM sales_payment_allocation a JOIN sales_payment p "
        "ON p.company_id = a.company_id AND p.id = a.payment_id WHERE a.company_id = NEW.company_id "
        "AND a.invoice_id = NEW.id AND p.status = 'submitted'), 0)")


def _standing(alias: str, voucher_type: str) -> str:
    """The document under `alias` has no reversal posting: its own posting was never reversed."""
    return (f"NOT EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            f"AND r.reverses_posting_id = o.id WHERE o.company_id = {alias}.company_id "
            f"AND o.voucher_type = '{voucher_type}' AND o.voucher_id = {alias}.id)")


CREDITS = ("COALESCE((SELECT sum(c.total::numeric) FROM sales_credit_note c WHERE c.company_id = NEW.company_id "
           f"AND c.invoice_id = NEW.id AND {_standing('c', 'sales_credit_note')}), 0)")
DISCOUNTS = ("COALESCE((SELECT sum(d.amount::numeric) FROM sales_invoice_discount d "
             f"WHERE d.company_id = NEW.company_id AND d.invoice_id = NEW.id AND {_standing('d', 'sales_discount')}), 0)")
WRITEOFFS = ("COALESCE((SELECT sum(w.amount::numeric) FROM sales_write_off w "
             f"WHERE w.company_id = NEW.company_id AND w.invoice_id = NEW.id AND {_standing('w', 'sales_write_off')}), 0)")
# Both postings' rows are this transaction's own: the epoch-correct id of the reversal posting's xmin is
# still in progress, so a direct update with no write-off reversal now finds none and stays refused.
WRITEOFF_UNDONE_NOW = """EXISTS (SELECT 1 FROM sales_write_off w
    JOIN posting o ON o.company_id = w.company_id AND o.voucher_type = 'sales_write_off' AND o.voucher_id = w.id
    JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
    WHERE w.company_id = NEW.company_id AND w.invoice_id = NEW.id
      AND pg_xact_status(erpclaw_sales_full_id(r.xmin::text::bigint, pg_current_xact_id())) = 'in progress')"""
TRANSITIONS = ("NEW.status = OLD.status OR (OLD.status = 'draft' AND NEW.status IN ('submitted', 'cancelled')) "
               f"OR (OLD.status IN {OPEN} AND NEW.status IN {OPEN}) "
               "OR (OLD.status IN ('submitted', 'partly_paid') AND NEW.status = 'written_off') "
               "OR (OLD.status = 'submitted' AND NEW.status = 'cancelled') "
               f"OR (OLD.status = 'written_off' AND NEW.status IN ('submitted', 'partly_paid') AND {WRITEOFF_UNDONE_NOW})")
REVERSED = ("NOT EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            "AND r.reverses_posting_id = o.id\n                    WHERE o.company_id = NEW.company_id "
            "AND o.voucher_type = 'sales_invoice' AND o.voucher_id = NEW.id)")
GUARD = f"({LIVE} <> 0 OR {CREDITS} <> 0 OR {DISCOUNTS} <> 0 OR {WRITEOFFS} <> 0\n     OR {REVERSED})"
MESSAGE = ('sales_invoice: a submitted invoice is cancelled only with no payment, credit note, discount or '
           'write-off standing and its posting reversed')

# As sales_0009 made it.
PAYMENT_FIXED = ("number", "customer_id", "posting_date", "currency", "amount", "method",
                 "reference", "operation_key", "created_at")
REFUND_UNDONE_NOW = """EXISTS (SELECT 1 FROM sales_refund_allocation ra
    JOIN posting o ON o.company_id = ra.company_id AND o.voucher_type = 'sales_refund' AND o.voucher_id = ra.refund_id
    JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
    WHERE ra.company_id = NEW.company_id AND ra.payment_id = NEW.id
      AND ra.amount::numeric = NEW.unallocated::numeric - OLD.unallocated::numeric
      AND pg_xact_status(erpclaw_sales_full_id(r.xmin::text::bigint, pg_current_xact_id())) = 'in progress')"""


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def _reversed(voucher_type: str) -> str:
    return ("EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            "AND r.reverses_posting_id = o.id WHERE o.company_id = NEW.company_id "
            f"AND o.voucher_type = '{voucher_type}' AND o.voucher_id = NEW.id)")


def _invoice_function(path: str) -> str:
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
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND {GUARD} THEN
    RAISE EXCEPTION '{MESSAGE}';
  END IF;
  RETURN NEW;
END $$"""


def _payment_function(path: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION erpclaw_sales_payment_update() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER {path}
AS $$ BEGIN
  IF NOT (NEW.status = OLD.status OR (OLD.status = 'submitted' AND NEW.status = 'cancelled'))
     OR {_changed(('id', 'company_id') + PAYMENT_FIXED)}
     OR (NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key AND NEW.status = OLD.status)
  THEN RAISE EXCEPTION 'sales_payment: that change is refused, and status only moves forward';
  END IF;
  IF NEW.unallocated IS DISTINCT FROM OLD.unallocated
     AND NOT (NEW.unallocated::numeric < OLD.unallocated::numeric AND NEW.unallocated::numeric >= 0)
     AND NOT (NEW.unallocated::numeric > OLD.unallocated::numeric AND OLD.status = 'submitted'
              AND NEW.status = 'submitted' AND {REFUND_UNDONE_NOW})
  THEN RAISE EXCEPTION 'sales_payment: that change of unallocated is refused, it only goes down and never below zero';
  END IF;
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND NOT {_reversed('sales_payment')} THEN
    RAISE EXCEPTION 'sales_payment: a payment is marked reversed only once its posting is reversed';
  END IF;
  RETURN NEW;
END $$"""


# As sales_0018 wrote it (the exchange revaluation's two types kept), with the four reversals of the documents
# that change what a customer owes.
RECEIVABLE_SOURCE = (
    "CREATE OR REPLACE FUNCTION erpclaw_receivable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
    "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
    "AND a.account_type = 'receivable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
    "AND (p.voucher_type IN ('sales_invoice', 'sales_payment', 'sales_payment:reversal', 'sales_credit_note', "
    "'sales_invoice:reversal', 'sales_discount', 'sales_write_off', 'sales_refund', "
    "'currency_revaluation', 'currency_revaluation_reversal', "
    "'sales_credit_note:reversal', 'sales_discount:reversal', 'sales_write_off:reversal', "
    "'sales_refund:reversal') OR (p.voucher_type = 'opening' "
    "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
    "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
    "AND a.status = 'consumed')))) THEN "
    "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'receivable_source_not_allowed'; "
    "END IF; RETURN NEW; END $$")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # SECURITY DEFINER with the books' schema pinned, as sales_0002: both rules read documents and postings the
    # runtime role may not read in full, and no session's temporary table can stand in for them.
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(_invoice_function(path))
    op.execute(_payment_function(path))
    op.execute(RECEIVABLE_SOURCE)


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
