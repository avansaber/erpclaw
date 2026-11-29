"""A payment's unallocated credit only goes down, never below zero.

Revision ID: sales_0009
Revises: sales_0008
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- The payment trigger (`erpclaw_sales_payment_update`) refuses a change of
  `unallocated` unless the new value is lower than the old and not below
  zero. A refund lowers it (sales_0007); nothing raises it, so any raise or
  any move below zero is refused at the database.
- Every other payment rule stays as sales_0007 made it: the frozen columns,
  the status rule, the cancel key, and the reversal check.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0009'
down_revision = 'sales_0008'
branch_labels = None
depends_on = None
creates = ()  # a trigger rule only

# As sales_0007 made it, still without `unallocated`: a refund decrements the
# credit left on a submitted payment, and the frozen list would refuse every
# refund. The new guard below refuses any other change of `unallocated`.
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
  IF NEW.unallocated IS DISTINCT FROM OLD.unallocated
     AND NOT (NEW.unallocated::numeric < OLD.unallocated::numeric AND NEW.unallocated::numeric >= 0)
  THEN RAISE EXCEPTION 'sales_payment: that change of unallocated is refused, it only goes down and never below zero';
  END IF;
  IF NEW.status = 'cancelled' AND OLD.status = 'submitted' AND NOT {_reversed('sales_payment')} THEN
    RAISE EXCEPTION 'sales_payment: a payment is marked reversed only once its posting is reversed';
  END IF;
  RETURN NEW;
END $$""")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
