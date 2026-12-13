"""The order rule's same-transaction test rebuilds the full transaction id, so it holds after wraparound.

Revision ID: sales_0019
Revises: sales_0018
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- New `erpclaw_sales_full_id(xmin32, current_id)`: the 64-bit id of a row's 32-bit `xmin` in the epoch that
  puts it nearest the current top-level id (`pg_current_xact_id`), within half the 32-bit range either way.
  A row written under a savepoint carries the subtransaction's id, just above its parent's, so the nearest
  epoch is still its own, including when the wrap falls between the parent and the subtransaction.
- The order rule (`erpclaw_sales_order_update`) is rewritten from sales_0017's text with only its three
  same-transaction tests changed: `pg_xact_status(erpclaw_sales_full_id(x.xmin::text::bigint,
  pg_current_xact_id())) = 'in progress'` in place of the epoch-free status test on the bare cast.
  The status test itself is unchanged, so a direct update without a cancel or a return in the same
  transaction is still refused. Every other line stays as sales_0017 made it: the frozen columns, the
  revision steps, the cancel of a fully returned order, and the return step back.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0019'
down_revision = 'sales_0018'
branch_labels = None
depends_on = None
creates = ()  # two functions only: the rebuild and the order rule it serves


def _full_id_function(path: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION erpclaw_sales_full_id(xmin32 bigint, current_id xid8)
RETURNS xid8 LANGUAGE sql IMMUTABLE {path}
AS $$ SELECT (CASE WHEN base + xmin32 - cur > 2147483648 THEN base + xmin32 - 4294967296
WHEN base + xmin32 - cur < -2147483648 THEN base + xmin32 + 4294967296
ELSE base + xmin32 END)::text::xid8
FROM (SELECT (current_id::text::bigint / 4294967296) * 4294967296 AS base,
current_id::text::bigint AS cur) AS s $$"""


ORDER_STATUSES = "status in ('submitted','partly_delivered','delivered','completed','cancelled')"
FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'submitted' AND NEW.status IN "
           "('partly_delivered', 'delivered', 'completed')) OR (OLD.status = 'partly_delivered' AND NEW.status IN "
           "('delivered', 'completed')) OR (OLD.status = 'delivered' AND NEW.status = 'completed')")
# Both rows are still in progress in this transaction: pg_xact_status on the epoch-correct id sees through
# the approval's savepoint (writes under it carry a subtransaction id, not go straight to
# pg_current_xact_id) and holds after the 32-bit id wraps, so a direct update without a cancel in the same
# transaction finds none and stays refused.
CANCELLED_NOW = """EXISTS (SELECT 1 FROM sales_invoice_line il
    JOIN sales_invoice_delivery idl ON idl.company_id = NEW.company_id AND idl.invoice_line_id = il.id
    JOIN sales_delivery_line dl ON dl.company_id = NEW.company_id AND dl.id = idl.delivery_line_id
    JOIN sales_order_line ol ON ol.company_id = NEW.company_id AND ol.id = dl.order_line_id
    JOIN sales_invoice inv ON inv.company_id = NEW.company_id AND inv.id = il.invoice_id
    JOIN posting o ON o.company_id = NEW.company_id AND o.voucher_type = 'sales_invoice' AND o.voucher_id = inv.id
    JOIN posting r ON r.company_id = o.company_id AND r.reverses_posting_id = o.id
    WHERE ol.order_id = NEW.id AND inv.status = 'cancelled'
      AND pg_xact_status(erpclaw_sales_full_id(inv.xmin::text::bigint, pg_current_xact_id())) = 'in progress'
      AND pg_xact_status(erpclaw_sales_full_id(r.xmin::text::bigint, pg_current_xact_id())) = 'in progress')"""
BACK = f"(OLD.status = 'completed' AND NEW.status = 'delivered' AND {CANCELLED_NOW})"
RETURNED_NOW = """EXISTS (SELECT 1 FROM sales_return r
    JOIN sales_delivery d ON d.company_id = r.company_id AND d.id = r.delivery_id
    WHERE r.company_id = NEW.company_id AND d.order_id = NEW.id
      AND pg_xact_status(erpclaw_sales_full_id(r.xmin::text::bigint, pg_current_xact_id())) = 'in progress')"""
RETURN_BACK = ("(OLD.status IN ('completed', 'delivered', 'partly_delivered') AND "
               f"NEW.status IN ('partly_delivered', 'submitted') AND {RETURNED_NOW})")
LEFT_DELIVERED = """EXISTS (SELECT 1 FROM sales_delivery d
    JOIN sales_delivery_line dl ON dl.company_id = d.company_id AND dl.delivery_id = d.id
    WHERE d.company_id = NEW.company_id AND d.order_id = NEW.id
      AND dl.quantity::numeric > COALESCE((SELECT SUM(rl.qty::numeric) FROM sales_return_line rl
        JOIN sales_return r ON r.company_id = rl.company_id AND r.id = rl.return_id
        WHERE rl.company_id = dl.company_id AND rl.delivery_line_id = dl.id), 0))"""


def _order_function(path: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION erpclaw_sales_order_update() RETURNS trigger LANGUAGE plpgsql {path}
AS $$ BEGIN
  IF OLD.status = 'cancelled' THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.company_id IS DISTINCT FROM OLD.company_id
     OR NEW.number IS DISTINCT FROM OLD.number OR NEW.customer_id IS DISTINCT FROM OLD.customer_id
     OR NEW.posting_date IS DISTINCT FROM OLD.posting_date OR NEW.currency IS DISTINCT FROM OLD.currency
     OR NEW.operation_key IS DISTINCT FROM OLD.operation_key OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.import_ref IS DISTINCT FROM OLD.import_ref THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  IF OLD.status = 'submitted' AND NEW.status = 'cancelled' THEN
    IF OLD.cancelled_at IS NOT NULL OR NEW.cancelled_at IS NULL THEN
      RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
    END IF;
    IF NEW.revision IS DISTINCT FROM OLD.revision
       OR NEW.delivery_date IS DISTINCT FROM OLD.delivery_date
       OR NEW.total IS DISTINCT FROM OLD.total
       OR NEW.discount_percent IS DISTINCT FROM OLD.discount_percent
       OR NEW.discount_amount IS DISTINCT FROM OLD.discount_amount
       OR NEW.ship_to_address_id IS DISTINCT FROM OLD.ship_to_address_id THEN
      RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
    END IF;
    IF {LEFT_DELIVERED} THEN
      RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.status = 'cancelled' THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  IF NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  IF NEW.revision IS DISTINCT FROM OLD.revision THEN
    IF NOT (OLD.status = 'submitted' AND NEW.status = 'submitted' AND NEW.revision = OLD.revision + 1) THEN
      RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
    END IF;
    IF EXISTS (SELECT 1 FROM sales_delivery WHERE company_id = NEW.company_id AND order_id = NEW.id) THEN
      RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM sales_order_revision WHERE company_id = NEW.company_id AND order_id = NEW.id
                   AND revision = OLD.revision) THEN
      RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.delivery_date IS DISTINCT FROM OLD.delivery_date
     OR NEW.total IS DISTINCT FROM OLD.total
     OR NEW.discount_percent IS DISTINCT FROM OLD.discount_percent
     OR NEW.discount_amount IS DISTINCT FROM OLD.discount_amount
     OR NEW.ship_to_address_id IS DISTINCT FROM OLD.ship_to_address_id THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  IF NOT ({FORWARD} OR {BACK} OR {RETURN_BACK}) THEN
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
    op.execute(_full_id_function(path))
    op.execute(_order_function(path))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
