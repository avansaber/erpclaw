"""A cancelled order invoice moves its order from completed back to delivered.

Revision ID: sales_0011
Revises: sales_0010
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- The order trigger (`erpclaw_sales_order_update`) also allows `completed`
  to `delivered`, only when an invoice of that order is cancelled in the
  same-transaction guard: the trigger checks
  that an invoice billed from this order's deliveries stands cancelled
  with its reversal posting made in the current transaction (both rows
  still in progress, by txid_status), the same pattern as the refund raise. A cancelled invoice never undoes a delivery, so no other
  backward move is needed; every other backward move stays refused.
- Every other order rule stays as sales_0003 made it: the forward moves,
  the frozen columns, and the append-only documents.
Downgrade restores the sales_0003 function.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0011'
down_revision = 'sales_0010'
branch_labels = None
depends_on = None
creates = ()  # a trigger rule only

# As sales_0003 made them.
ORDER_FIXED = ("number", "customer_id", "posting_date", "delivery_date", "currency", "total", "operation_key",
               "created_at")
FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'submitted' AND NEW.status IN "
           "('partly_delivered', 'delivered', 'completed')) OR (OLD.status = 'partly_delivered' AND NEW.status IN "
           "('delivered', 'completed')) OR (OLD.status = 'delivered' AND NEW.status = 'completed')")
# An invoice of this order cancelled in the current transaction: billed from
# this order's deliveries, standing cancelled, with its reversal posting made
# now. Both rows are still in progress in this transaction (txid_status,
# which sees through the approval's savepoint: writes under it carry a
# subtransaction id, not pg_current_xact_id), so a direct update without a
# cancel in the same transaction finds none and stays refused.
CANCELLED_NOW = """EXISTS (SELECT 1 FROM sales_invoice_line il
    JOIN sales_invoice_delivery idl ON idl.company_id = NEW.company_id AND idl.invoice_line_id = il.id
    JOIN sales_delivery_line dl ON dl.company_id = NEW.company_id AND dl.id = idl.delivery_line_id
    JOIN sales_order_line ol ON ol.company_id = NEW.company_id AND ol.id = dl.order_line_id
    JOIN sales_invoice inv ON inv.company_id = NEW.company_id AND inv.id = il.invoice_id
    JOIN posting o ON o.company_id = NEW.company_id AND o.voucher_type = 'sales_invoice' AND o.voucher_id = inv.id
    JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
    WHERE ol.order_id = NEW.id AND inv.status = 'cancelled'
      AND txid_status(inv.xmin::text::bigint) = 'in progress'
      AND txid_status(r.xmin::text::bigint) = 'in progress')"""
BACK = f"(OLD.status = 'completed' AND NEW.status = 'delivered' AND {CANCELLED_NOW})"


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def _function(path: str, allowed: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION erpclaw_sales_order_update() RETURNS trigger LANGUAGE plpgsql {path}
AS $$ BEGIN
  IF NOT ({allowed}) OR {_changed(('id', 'company_id') + ORDER_FIXED)} THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  RETURN NEW;
END $$"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(_function(path, f"{FORWARD} OR {BACK}"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(_function(path, FORWARD))
