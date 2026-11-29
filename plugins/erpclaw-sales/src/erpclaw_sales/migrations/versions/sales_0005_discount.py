"""Invoice discounts: a percent or a fixed amount off at creation, and discounts after submit.

Revision ID: sales_0005
Revises: sales_0004
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_invoice` gains two nullable columns for the creation path:
  `discount_percent` (the percent, or null) and `discount_amount` (the money
  off: the fixed amount, or the computed money when a percent is given). Both
  stay null when no discount was given. Once submitted they are fixed, like
  the total.
- `sales_invoice_discount`: one row per after-submit discount (its invoice,
  amount, reason and posting date). Append-only, like an allocation.
- The invoice trigger's outstanding rule becomes the total less the
  allocations of payments still standing, less its credit notes, and less its
  posted discounts. A submitted invoice is cancelled only with none of those
  standing and its posting reversed.
- The receivable-source backstop admits the after-submit discount posting
  (and the two later sales postings to the receivable), so the discount's
  ledger lines post. The Python gate is extended in `discounts.py`.
Existing invoices keep their statuses and outstanding: none has a discount.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, scale_check, sign_check

revision = 'sales_0005'
down_revision = 'sales_0004'
branch_labels = None
depends_on = None
creates = ('sales_invoice_discount',)

# As sales_0003 made them, plus the two discount columns (fixed once submitted, like the total).
INVOICE_FIXED = ("number", "customer_id", "posting_date", "due_date", "currency", "total", "discount_percent",
                 "discount_amount", "operation_key", "submit_operation_key", "created_at")
OPEN = "('submitted', 'partly_paid', 'paid', 'credited')"
LIVE = ("COALESCE((SELECT sum(a.amount::numeric) FROM sales_payment_allocation a JOIN sales_payment p "
        "ON p.company_id = a.company_id AND p.id = a.payment_id WHERE a.company_id = NEW.company_id "
        "AND a.invoice_id = NEW.id AND p.status = 'submitted'), 0)")
CREDITS = ("COALESCE((SELECT sum(c.total::numeric) FROM sales_credit_note c WHERE c.company_id = NEW.company_id "
           "AND c.invoice_id = NEW.id), 0)")
DISCOUNTS = ("COALESCE((SELECT sum(d.amount::numeric) FROM sales_invoice_discount d "
             "WHERE d.company_id = NEW.company_id AND d.invoice_id = NEW.id), 0)")


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.add_column('sales_invoice', sa.Column('discount_percent', sa.String(length=40), nullable=True))
    op.add_column('sales_invoice', sa.Column('discount_amount', sa.String(length=40), nullable=True))
    op.create_check_constraint('ck_sales_invoice_discount_amount_scale', 'sales_invoice',
                               scale_check('discount_amount', 'currency'))
    op.create_check_constraint('ck_sales_invoice_discount_amount_sign', 'sales_invoice',
                               sign_check('discount_amount', 'positive'))
    op.create_check_constraint('ck_sales_invoice_discount_percent_shape', 'sales_invoice',
                               rate_check('discount_percent'))
    op.create_check_constraint('ck_sales_invoice_discount_percent_range', 'sales_invoice',
                               'discount_percent::numeric < 100')
    op.create_table('sales_invoice_discount',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('reason', sa.String(length=140), nullable=True),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'invoice_id', 'currency'],
                                ['sales_invoice.company_id', 'sales_invoice.id', 'sales_invoice.currency'],
                                name='fk_sales_discount_invoice'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_discount_company_id'),
        sa.UniqueConstraint('operation_key', name='uq_sales_discount_operation_key'),
        sa.CheckConstraint(scale_check('amount', 'currency'),
                           name='ck_sales_invoice_discount_amount_scale'),
        sa.CheckConstraint(sign_check('amount', 'positive'), name='ck_sales_invoice_discount_amount_sign'))
    op.execute('CREATE TRIGGER sales_invoice_discount_no_change BEFORE UPDATE OR DELETE ON sales_invoice_discount '
               'FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute('CREATE TRIGGER sales_invoice_discount_no_truncate BEFORE TRUNCATE ON sales_invoice_discount '
               'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')
    # SECURITY DEFINER with the books' schema pinned, as sales_0002: the invoice rule reads payments, credit
    # notes, discounts and postings the runtime role may not read in full, and no session's temporary table
    # can stand in for them.
    path = f"SET search_path = {schema}, pg_temp"
    transitions = ("NEW.status = OLD.status OR (OLD.status = 'draft' AND NEW.status IN ('submitted', 'cancelled')) "
                   f"OR (OLD.status IN {OPEN} AND NEW.status IN {OPEN}) "
                   "OR (OLD.status = 'submitted' AND NEW.status = 'cancelled')")
    op.execute(f"""CREATE OR REPLACE FUNCTION erpclaw_sales_invoice_update() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER {path}
AS $$ BEGIN
  IF NOT ({transitions}) OR {_changed(('id', 'company_id'))}
     OR (OLD.status <> 'draft' AND ({_changed(INVOICE_FIXED)}))
     OR (OLD.cancel_operation_key IS NOT NULL AND NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key)
  THEN RAISE EXCEPTION 'sales_invoice: that change is refused once it is submitted; status only moves forward, except back among submitted, partly paid, paid and credited as payments and credits move, and never to a draft';
  END IF;
  IF NEW.status IN {OPEN} AND NEW.outstanding::numeric <> NEW.total::numeric - {LIVE} - {CREDITS} - {DISCOUNTS} THEN
    RAISE EXCEPTION 'sales_invoice: outstanding must be the total less the allocations of payments still standing, its credit notes and its discounts';
  END IF;
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND ({LIVE} <> 0 OR {CREDITS} <> 0 OR {DISCOUNTS} <> 0
     OR NOT EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
                    WHERE o.company_id = NEW.company_id AND o.voucher_type = 'sales_invoice' AND o.voucher_id = NEW.id)) THEN
    RAISE EXCEPTION 'sales_invoice: a submitted invoice is cancelled only with no payment, credit note or discount standing and its posting reversed';
  END IF;
  RETURN NEW;
END $$""")
    # The receivable-source backstop (core 0019) allows only the voucher types
    # it names. The after-submit discount posts Dr 4120 against Cr 1200 with
    # the customer, so its voucher type must be admitted, as must the two
    # later sales postings to the receivable (write-off, refund).
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_receivable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
        "AND a.account_type = 'receivable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
        "AND (p.voucher_type IN ('sales_invoice', 'sales_payment', 'sales_payment:reversal', 'sales_credit_note', "
        "'sales_invoice:reversal', 'sales_discount', 'sales_write_off', 'sales_refund') OR (p.voucher_type = 'opening' "
        "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
        "AND a.status = 'consumed')))) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'receivable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
