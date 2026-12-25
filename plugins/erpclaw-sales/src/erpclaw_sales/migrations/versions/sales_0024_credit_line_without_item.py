"""A credit note can take back a line that has no item, and a refund can stand on an invoice.

Revision ID: sales_0024
Revises: sales_0023
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_credit_note_line`: `item_id` can be empty; new nullable `account_id` (a key to the account in the same
  company), `note` and `deposit_invoice_id` (a key to the deposit invoice in the same company). The rate and amount
  checks let a line that names a deposit invoice go below zero, and only such a line (as the invoice line's checks
  do, sales_0021); every other line keeps its rule. A line needs an item or an account. Every old line has an item
  and none of the new columns, so all pass and mean what they meant.
- `sales_refund_allocation`: new nullable `invoice_id` (a key to the invoice in the same company). The key of a
  row is now (refund, payment, invoice), an empty invoice counting as one value. An old row has no invoice: it
  came from the money ahead of its payment, as it always did.
- `ck_sales_invoice_submitted_owes` asks only for more than zero: money given back on an invoice can lift what it
  owes above its total. `partly_paid` keeps its check. Every old row passes.
- The invoice rule (`erpclaw_sales_invoice_update`) is rewritten from sales_0020's text: what is paid on an
  invoice is its payments that stand less the refunds on it that stand, in the outstanding rule; the cancel guard
  asks for the payments and for the refunds on the invoice, each on its own, never their difference.
- The payment rule (`erpclaw_sales_payment_update`) is rewritten from sales_0020's text: the one raise of
  `unallocated` that a refund's undo allows counts only the rows of that refund that stand on no invoice.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, sign_check

revision = 'sales_0024'
down_revision = 'sales_0023'
branch_labels = None
depends_on = None
creates = ()


def _deduction_or(plain: str, below_zero: str) -> str:
    return (f"(deposit_invoice_id IS NULL AND ({plain})) OR "
            f"(deposit_invoice_id IS NOT NULL AND ({below_zero}))")


CREDIT_RATE = _deduction_or(rate_check("rate"), "rate ~ '^-(0|[1-9][0-9]*)(\\.[0-9]{1,4})?$' AND rate ~ '[1-9]'")
CREDIT_AMOUNT_SIGN = _deduction_or(sign_check("amount", "not_negative"), "amount ~ '^-' AND amount ~ '[1-9]'")
OLD_CREDIT_RATE = rate_check("rate")
OLD_CREDIT_AMOUNT_SIGN = sign_check("amount", "not_negative")

# As sales_0020 made them, with the refunds on an invoice counted where the payments are.
INVOICE_FIXED = ("number", "customer_id", "posting_date", "due_date", "currency", "total", "discount_percent",
                 "discount_amount", "operation_key", "submit_operation_key", "created_at")
OPEN = "('submitted', 'partly_paid', 'paid', 'credited')"
OUTSTANDING_OPEN = "('submitted', 'partly_paid', 'paid', 'credited', 'written_off')"
PAYMENTS = ("COALESCE((SELECT sum(a.amount::numeric) FROM sales_payment_allocation a JOIN sales_payment p "
            "ON p.company_id = a.company_id AND p.id = a.payment_id WHERE a.company_id = NEW.company_id "
            "AND a.invoice_id = NEW.id AND p.status = 'submitted'), 0)")


def _standing(alias: str, voucher_type: str) -> str:
    """The document under `alias` has no reversal posting: its own posting was never reversed."""
    return (f"NOT EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            f"AND r.reverses_posting_id = o.id WHERE o.company_id = {alias}.company_id "
            f"AND o.voucher_type = '{voucher_type}' AND o.voucher_id = {alias}.id)")


REFUNDS = ("COALESCE((SELECT sum(ra.amount::numeric) FROM sales_refund_allocation ra JOIN sales_refund rf "
           "ON rf.company_id = ra.company_id AND rf.id = ra.refund_id WHERE ra.company_id = NEW.company_id "
           f"AND ra.invoice_id = NEW.id AND {_standing('rf', 'sales_refund')}), 0)")
PAID = f"({PAYMENTS} - {REFUNDS})"
CREDITS = ("COALESCE((SELECT sum(c.total::numeric) FROM sales_credit_note c WHERE c.company_id = NEW.company_id "
           f"AND c.invoice_id = NEW.id AND {_standing('c', 'sales_credit_note')}), 0)")
DISCOUNTS = ("COALESCE((SELECT sum(d.amount::numeric) FROM sales_invoice_discount d "
             f"WHERE d.company_id = NEW.company_id AND d.invoice_id = NEW.id AND {_standing('d', 'sales_discount')}), 0)")
WRITEOFFS = ("COALESCE((SELECT sum(w.amount::numeric) FROM sales_write_off w "
             f"WHERE w.company_id = NEW.company_id AND w.invoice_id = NEW.id AND {_standing('w', 'sales_write_off')}), 0)")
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
GUARD = (f"({PAYMENTS} <> 0 OR {REFUNDS} <> 0 OR {CREDITS} <> 0 OR {DISCOUNTS} <> 0 OR {WRITEOFFS} <> 0\n"
         f"     OR {REVERSED})")
MESSAGE = ('sales_invoice: a submitted invoice is cancelled only with no payment, credit note, discount or '
           'write-off standing and its posting reversed')

PAYMENT_FIXED = ("number", "customer_id", "posting_date", "currency", "amount", "method",
                 "reference", "operation_key", "created_at")
# Only the parts of a refund that stand on no invoice came from the money ahead of this payment.
REFUND_UNDONE_NOW = """EXISTS (SELECT 1 FROM sales_refund_allocation ra
    JOIN posting o ON o.company_id = ra.company_id AND o.voucher_type = 'sales_refund' AND o.voucher_id = ra.refund_id
    JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
    WHERE ra.company_id = NEW.company_id AND ra.payment_id = NEW.id AND ra.invoice_id IS NULL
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
  IF NEW.status IN {OUTSTANDING_OPEN} AND NEW.outstanding::numeric <> NEW.total::numeric - {PAID} - {CREDITS} - {DISCOUNTS} - {WRITEOFFS} THEN
    RAISE EXCEPTION 'sales_invoice: outstanding must be the total less what is paid on it (the allocations of payments still standing, less the refunds on it still standing), its credit notes, its discounts and its write-offs';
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


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()

    # the credit note line
    op.alter_column("sales_credit_note_line", "item_id", existing_type=sa.String(length=36), nullable=True)
    op.add_column("sales_credit_note_line", sa.Column("account_id", sa.String(length=36), nullable=True))
    op.add_column("sales_credit_note_line", sa.Column("note", sa.Text(), nullable=True))
    op.add_column("sales_credit_note_line", sa.Column("deposit_invoice_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_sales_credit_note_line_account", "sales_credit_note_line", "account",
                          ["company_id", "account_id"], ["company_id", "id"])
    op.create_foreign_key("fk_sales_credit_note_line_deposit_invoice", "sales_credit_note_line", "sales_invoice",
                          ["company_id", "deposit_invoice_id"], ["company_id", "id"])
    op.drop_constraint("ck_sales_credit_note_line_rate", "sales_credit_note_line", type_="check")
    op.create_check_constraint("ck_sales_credit_note_line_rate", "sales_credit_note_line", CREDIT_RATE)
    op.drop_constraint("ck_sales_credit_note_line_amount_sign", "sales_credit_note_line", type_="check")
    op.create_check_constraint("ck_sales_credit_note_line_amount_sign", "sales_credit_note_line", CREDIT_AMOUNT_SIGN)
    op.create_check_constraint("ck_sales_credit_note_line_item_or_account", "sales_credit_note_line",
                               "item_id IS NOT NULL OR account_id IS NOT NULL")

    # the refund's parts can stand on an invoice
    op.add_column("sales_refund_allocation", sa.Column("invoice_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_sales_refund_allocation_invoice", "sales_refund_allocation", "sales_invoice",
                          ["company_id", "invoice_id"], ["company_id", "id"])
    op.drop_constraint("uq_sales_refund_allocation_item", "sales_refund_allocation", type_="unique")
    op.execute("ALTER TABLE sales_refund_allocation ADD CONSTRAINT uq_sales_refund_allocation_item "
               "UNIQUE NULLS NOT DISTINCT (refund_id, payment_id, invoice_id)")

    # an invoice that owes more than its total, while money given back stands on it
    op.drop_constraint("ck_sales_invoice_submitted_owes", "sales_invoice", type_="check")
    op.create_check_constraint("ck_sales_invoice_submitted_owes", "sales_invoice",
                               "status <> 'submitted' OR outstanding::numeric > 0")

    # SECURITY DEFINER with the books' schema pinned, as sales_0020
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(_invoice_function(path))
    op.execute(_payment_function(path))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
