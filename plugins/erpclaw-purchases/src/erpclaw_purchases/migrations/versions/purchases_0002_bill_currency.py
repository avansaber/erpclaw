"""Bill currency: rate and functional total on purchase bills.

Revision ID: purchases_0002
Revises: purchases_0001
Data class: schema

purchase_bill gains rate (nullable, null when home), functional_currency and
functional_total. Old rows are home-only: rate null and functional equals the
stored total. The submitted-fixed guard admits the new columns as fixed.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate8_check, scale_check, sign_check

revision = 'purchases_0002'
down_revision = 'purchases_0001'
branch_labels = None
depends_on = None
creates = ()

BILL_FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'draft' AND NEW.status = 'submitted')")
BILL_FIXED = ("number", "supplier_id", "bill_date", "due_date", "reference", "currency", "total",
              "rate", "functional_currency", "functional_total",
              "operation_key", "submit_operation_key", "created_at")


def _changed(columns, op_new="NEW", op_old="OLD", distinct="IS NOT") -> str:
    return " OR ".join(f"{op_new}.{c} {distinct} {op_old}.{c}" for c in columns)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("purchase_bill", sa.Column("rate", sa.String(length=40), nullable=True))
    op.add_column("purchase_bill", sa.Column("functional_currency", sa.String(length=3), nullable=True))
    op.add_column("purchase_bill", sa.Column("functional_total", sa.String(length=40), nullable=True))

    op.execute("UPDATE purchase_bill SET functional_currency = currency, functional_total = total")

    for column, length in (("functional_currency", 3), ("functional_total", 40)):
        op.alter_column("purchase_bill", column, existing_type=sa.String(length=length), nullable=False)

    op.create_foreign_key("fk_purchase_bill_functional", "purchase_bill", "currency",
                          ["functional_currency"], ["code"])
    op.create_check_constraint("ck_purchase_bill_rate", "purchase_bill", rate8_check("rate"))
    op.create_check_constraint("ck_purchase_bill_rate_home", "purchase_bill",
                               "(currency = functional_currency AND rate IS NULL) OR "
                               "(currency <> functional_currency AND rate IS NOT NULL)")
    op.create_check_constraint("ck_purchase_bill_functional_total_scale", "purchase_bill",
                               scale_check("functional_total", "functional_currency"))
    op.create_check_constraint("ck_purchase_bill_functional_total_sign", "purchase_bill",
                               sign_check("functional_total", "positive"))

    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_purchase_bill_update() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF NOT ({BILL_FORWARD}) OR {_changed(('id', 'company_id'), distinct='IS DISTINCT FROM')} "
        f"OR (OLD.status <> 'draft' AND ({_changed(BILL_FIXED, distinct='IS DISTINCT FROM')})) "
        f"THEN "
        f"RAISE EXCEPTION 'purchase_bill: that change is refused once it is submitted, and status only moves "
        f"forward'; END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
