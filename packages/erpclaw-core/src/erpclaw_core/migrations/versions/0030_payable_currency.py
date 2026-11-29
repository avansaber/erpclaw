"""Payable currency: rate and functional amounts on items, payments and allocations.

Revision ID: 0030
Revises: 0029
Data class: schema

supplier_payable and supplier_payment gain rate (nullable, null when home),
functional_currency, functional_amount and functional_outstanding; the
allocation gains functional_amount. Old rows are home-only: rate null and
functional equals the stored amounts. The payable column guard admits
functional_outstanding.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate8_check, scale_check, sign_check

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None
creates = ()


def _functional(table: str, column: str, sign: str) -> list:
    return [sa.CheckConstraint(scale_check(column, "functional_currency"),
                               name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(sign_check(column, sign),
                               name=f"ck_{table}_{column}_sign")]


RATE_HOME = ("(currency = functional_currency AND rate IS NULL) OR "
             "(currency <> functional_currency AND rate IS NOT NULL)")


def upgrade() -> None:
    for table in ("supplier_payable", "supplier_payment"):
        op.add_column(table, sa.Column("rate", sa.String(length=40), nullable=True))
        op.add_column(table, sa.Column("functional_currency", sa.String(length=3), nullable=True))
        op.add_column(table, sa.Column("functional_amount", sa.String(length=40), nullable=True))
        op.add_column(table, sa.Column("functional_outstanding", sa.String(length=40), nullable=True))
    op.add_column("supplier_payment_allocation",
                  sa.Column("functional_amount", sa.String(length=40), nullable=True))

    # supplier_payable and supplier_payment admit only their named columns to
    # change, a reversed payment never changes again, and
    # supplier_payment_allocation refuses every UPDATE (0015): the guards step
    # aside for this one backfill and are put back in the same migration,
    # before any other change (the payable guard comes back at the end below,
    # admitting the new functional_outstanding).
    op.execute("DROP TRIGGER supplier_payable_columns ON supplier_payable")
    op.execute("DROP TRIGGER supplier_payment_columns ON supplier_payment")
    op.execute("DROP TRIGGER supplier_payment_reversed_once ON supplier_payment")
    op.execute("DROP TRIGGER supplier_payment_allocation_no_update ON supplier_payment_allocation")
    op.execute("UPDATE supplier_payable SET functional_currency = currency, "
               "functional_amount = amount, functional_outstanding = outstanding")
    op.execute("UPDATE supplier_payment SET functional_currency = currency, "
               "functional_amount = amount, functional_outstanding = unallocated")
    op.execute("UPDATE supplier_payment_allocation SET functional_amount = amount")
    op.execute("CREATE TRIGGER supplier_payment_columns BEFORE UPDATE ON supplier_payment "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_only_columns('status', 'reverse_operation_key')")
    op.execute("CREATE TRIGGER supplier_payment_reversed_once BEFORE UPDATE ON supplier_payment "
               "FOR EACH ROW WHEN (OLD.status = 'reversed') EXECUTE FUNCTION erpclaw_refuse_change()")
    op.execute("CREATE TRIGGER supplier_payment_allocation_no_update BEFORE UPDATE OR DELETE ON "
               "supplier_payment_allocation FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()")

    for table in ("supplier_payable", "supplier_payment"):
        for column in ("functional_currency", "functional_amount", "functional_outstanding"):
            op.alter_column(table, column, existing_type=sa.String(length=3 if "currency" in column else 40),
                            nullable=False)
    op.alter_column("supplier_payment_allocation", "functional_amount",
                    existing_type=sa.String(length=40), nullable=False)

    op.create_foreign_key("fk_supplier_payable_functional", "supplier_payable", "currency",
                          ["functional_currency"], ["code"])
    op.create_foreign_key("fk_supplier_payment_functional", "supplier_payment", "currency",
                          ["functional_currency"], ["code"])

    for table in ("supplier_payable", "supplier_payment"):
        op.create_check_constraint(f"ck_{table}_rate", table, rate8_check("rate"))
        op.create_check_constraint(f"ck_{table}_rate_home", table, RATE_HOME)
        for column, sign in (("functional_amount", "positive"),
                             ("functional_outstanding", "not_negative" if table == "supplier_payable" else "zero")):
            for check in _functional(table, column, sign):
                op.create_check_constraint(check.name, table, str(check.sqltext))
    op.create_check_constraint("ck_supplier_payable_functional_within_amount", "supplier_payable",
                               "functional_outstanding::numeric <= functional_amount::numeric")
    op.create_check_constraint("ck_supplier_payable_functional_open_owes", "supplier_payable",
                               "(status = 'open') = (functional_outstanding::numeric > 0)")
    op.create_check_constraint("ck_supplier_payment_allocation_functional_amount_sign",
                               "supplier_payment_allocation",
                               sign_check("functional_amount", "positive"))

    op.execute("DROP TRIGGER IF EXISTS supplier_payable_columns ON supplier_payable")
    op.execute("CREATE TRIGGER supplier_payable_columns BEFORE UPDATE ON supplier_payable "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_only_columns('outstanding', "
               "'functional_outstanding', 'status')")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
