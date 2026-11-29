"""Invoice currency: rate and functional amounts on sales invoices, a rate on payments.

Revision ID: sales_0008
Revises: sales_0007
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- Every sales amount scale check below is dropped and recreated with the same
  name and the widened SQL from db.scale_check (core 0028 seeded the full
  currency list; old books keep checks that know only the first six codes).
- `sales_invoice` gains `rate` (nullable, null when the invoice is in books
  currency), `functional_currency`, `functional_total` and
  `functional_outstanding`. Old rows are home-only: rate null and the
  functional columns equal the stored currency and amounts.
- `sales_payment` gains `rate` (nullable, written by payments).
- `sales_payment_allocation` gains `functional_amount` (written by payments; old
  rows keep the home rule, equal to the amount).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate8_check, scale_check, sign_check

revision = 'sales_0008'
down_revision = 'sales_0007'
branch_labels = None
depends_on = None
creates = ()

# (table, check name, amount column, currency column)
CHECKS = [
    ("sales_invoice", "ck_sales_invoice_total_scale", "total", "currency"),
    ("sales_invoice", "ck_sales_invoice_outstanding_scale", "outstanding", "currency"),
    ("sales_invoice_line", "ck_sales_invoice_line_amount_scale", "amount", "currency"),
    ("sales_payment", "ck_sales_payment_amount_scale", "amount", "currency"),
    ("sales_payment", "ck_sales_payment_unallocated_scale", "unallocated", "currency"),
    ("sales_payment_allocation", "ck_sales_payment_allocation_amount_scale", "amount", "currency"),
    ("sales_invoice_issue", "ck_sales_invoice_issue_cost_scale", "cost", "currency"),
    ("sales_order", "ck_sales_order_total_scale", "total", "currency"),
    ("sales_order_line", "ck_sales_order_line_amount_scale", "amount", "currency"),
    ("sales_delivery_line", "ck_sales_delivery_line_cost_scale", "cost", "currency"),
    ("sales_credit_note", "ck_sales_credit_note_total_scale", "total", "currency"),
    ("sales_credit_note_line", "ck_sales_credit_note_line_amount_scale", "amount", "currency"),
    ("sales_credit_note_return", "ck_sales_credit_note_return_cost_scale", "cost", "currency"),
    ("customer_opening_allocation", "ck_customer_opening_allocation_amount_scale", "amount", "currency"),
]

RATE_HOME = ("(currency = functional_currency AND rate IS NULL) OR "
             "(currency <> functional_currency AND rate IS NOT NULL)")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for table, name, column, currency_column in CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, scale_check(column, currency_column))

    op.add_column("sales_invoice", sa.Column("rate", sa.String(length=40), nullable=True))
    op.add_column("sales_invoice", sa.Column("functional_currency", sa.String(length=3), nullable=True))
    op.add_column("sales_invoice", sa.Column("functional_total", sa.String(length=40), nullable=True))
    op.add_column("sales_invoice", sa.Column("functional_outstanding", sa.String(length=40), nullable=True))
    op.add_column("sales_payment", sa.Column("rate", sa.String(length=40), nullable=True))
    op.add_column("sales_payment_allocation", sa.Column("functional_amount", sa.String(length=40), nullable=True))

    op.execute("UPDATE sales_invoice SET functional_currency = currency, functional_total = total, "
               "functional_outstanding = outstanding")
    # sales_payment_allocation is append-only since sales_0001: its guard
    # refuses every UPDATE, so the guard steps aside for this one backfill
    # and is put back in the same migration, before any other change.
    op.execute("DROP TRIGGER sales_payment_allocation_no_change ON sales_payment_allocation")
    op.execute("UPDATE sales_payment_allocation SET functional_amount = amount")
    op.execute("CREATE TRIGGER sales_payment_allocation_no_change BEFORE UPDATE OR DELETE ON "
               "sales_payment_allocation FOR EACH ROW EXECUTE FUNCTION erpclaw_sales_refuse()")

    for column, length in (("functional_currency", 3), ("functional_total", 40), ("functional_outstanding", 40)):
        op.alter_column("sales_invoice", column, existing_type=sa.String(length=length), nullable=False)
    op.alter_column("sales_payment_allocation", "functional_amount",
                    existing_type=sa.String(length=40), nullable=False)

    op.create_foreign_key("fk_sales_invoice_functional", "sales_invoice", "currency",
                          ["functional_currency"], ["code"])
    op.create_check_constraint("ck_sales_invoice_rate", "sales_invoice", rate8_check("rate"))
    op.create_check_constraint("ck_sales_invoice_rate_home", "sales_invoice", RATE_HOME)
    op.create_check_constraint("ck_sales_invoice_functional_total_scale", "sales_invoice",
                               scale_check("functional_total", "functional_currency"))
    op.create_check_constraint("ck_sales_invoice_functional_total_sign", "sales_invoice",
                               sign_check("functional_total", "positive"))
    op.create_check_constraint("ck_sales_invoice_functional_outstanding_scale", "sales_invoice",
                               scale_check("functional_outstanding", "functional_currency"))
    op.create_check_constraint("ck_sales_invoice_functional_outstanding_sign", "sales_invoice",
                               sign_check("functional_outstanding", "not_negative"))
    op.create_check_constraint("ck_sales_payment_rate", "sales_payment", rate8_check("rate"))
    op.create_check_constraint("ck_sales_payment_allocation_functional_amount_sign", "sales_payment_allocation",
                               sign_check("functional_amount", "positive"))


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
