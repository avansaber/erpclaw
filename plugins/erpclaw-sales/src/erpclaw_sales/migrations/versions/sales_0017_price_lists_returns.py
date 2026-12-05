"""Price lists with item rates and customer links, and returns against a delivery.

Revision ID: sales_0017
Revises: sales_0016
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- New `sales_price_list` (id, company, name unique per company, currency,
  created at). Insert only.
- New `sales_item_price` (id, company, price list, item, rate, updated at;
  unique per list and item). The rate stays above zero. Only the rate and
  the updated mark change afterwards.
- New `sales_customer_price` (id, company, customer, price list; unique per
  customer). Only the price list changes afterwards; the row may be removed
  to clear the link.
- New `sales_return` (id, company, number from the `SR` run, delivery link,
  posting date, currency, total cost, operation key, author, created at)
  and `sales_return_line` (return, line number, delivery line, quantity,
  cost, stock entry). Insert only.
- The order rule replaces `erpclaw_sales_order_update` and keeps each of its
  rules (the forward moves, the frozen columns, the revision steps, the back
  case of a cancelled order invoice in the same transaction). It adds: the
  status steps back to `partly_delivered` or `submitted` when a return of
  that order is written in the same transaction, and a submitted order with
  each delivery line returned in full may be cancelled.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, scale_check, sign_check

revision = 'sales_0017'
down_revision = 'sales_0016'
branch_labels = None
depends_on = None
creates = ('sales_price_list', 'sales_item_price', 'sales_customer_price', 'sales_return',
           'sales_return_line')

ORDER_STATUSES = "status in ('submitted','partly_delivered','delivered','completed','cancelled')"
FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'submitted' AND NEW.status IN "
           "('partly_delivered', 'delivered', 'completed')) OR (OLD.status = 'partly_delivered' AND NEW.status IN "
           "('delivered', 'completed')) OR (OLD.status = 'delivered' AND NEW.status = 'completed')")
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
RETURNED_NOW = """EXISTS (SELECT 1 FROM sales_return r
    JOIN sales_delivery d ON d.company_id = r.company_id AND d.id = r.delivery_id
    WHERE r.company_id = NEW.company_id AND d.order_id = NEW.id
      AND txid_status(r.xmin::text::bigint) = 'in progress')"""
RETURN_BACK = ("(OLD.status IN ('completed', 'delivered', 'partly_delivered') AND "
               f"NEW.status IN ('partly_delivered', 'submitted') AND {RETURNED_NOW})")
LEFT_DELIVERED = """EXISTS (SELECT 1 FROM sales_delivery d
    JOIN sales_delivery_line dl ON dl.company_id = d.company_id AND dl.delivery_id = d.id
    WHERE d.company_id = NEW.company_id AND d.order_id = NEW.id
      AND dl.quantity::numeric > COALESCE((SELECT SUM(rl.qty::numeric) FROM sales_return_line rl
        JOIN sales_return r ON r.company_id = rl.company_id AND r.id = rl.return_id
        WHERE rl.company_id = dl.company_id AND rl.delivery_line_id = dl.id), 0))"""


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


def _tables() -> None:
    op.create_table(
        'sales_price_list',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=140), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_price_list_company_id'),
        sa.UniqueConstraint('company_id', 'name', name='uq_sales_price_list_name'),
        sa.CheckConstraint("btrim(name) <> ''", name='ck_sales_price_list_name'),
    )
    op.create_table(
        'sales_item_price',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('price_list_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=False),
        sa.Column('rate', sa.String(length=40), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'price_list_id'],
                                ['sales_price_list.company_id', 'sales_price_list.id'],
                                name='fk_sales_item_price_price_list'),
        sa.ForeignKeyConstraint(['company_id', 'item_id'], ['item.company_id', 'item.id'],
                                name='fk_sales_item_price_item'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_item_price_company_id'),
        sa.UniqueConstraint('price_list_id', 'item_id', name='uq_sales_item_price_pair'),
        sa.CheckConstraint(rate_check('rate'), name='ck_sales_item_price_rate_shape'),
        sa.CheckConstraint(sign_check('rate', 'positive'), name='ck_sales_item_price_rate_sign'),
    )
    op.create_table(
        'sales_customer_price',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('price_list_id', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_sales_customer_price_customer'),
        sa.ForeignKeyConstraint(['company_id', 'price_list_id'],
                                ['sales_price_list.company_id', 'sales_price_list.id'],
                                name='fk_sales_customer_price_price_list'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_customer_price_company_id'),
        sa.UniqueConstraint('company_id', 'customer_id', name='uq_sales_customer_price_customer'),
    )
    op.create_table(
        'sales_return',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=40), nullable=False),
        sa.Column('delivery_id', sa.String(length=36), nullable=False),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('total_cost', sa.String(length=40), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_by', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'delivery_id'],
                                ['sales_delivery.company_id', 'sales_delivery.id'],
                                name='fk_sales_return_delivery'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_return_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_sales_return_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_sales_return_number'),
        sa.UniqueConstraint('operation_key', name='uq_sales_return_operation_key'),
        *_amount('sales_return', 'total_cost', 'not_negative'),
    )
    op.create_table(
        'sales_return_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('return_id', sa.String(length=36), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('delivery_line_id', sa.String(length=36), nullable=False),
        sa.Column('qty', sa.String(length=40), nullable=False),
        sa.Column('cost', sa.String(length=40), nullable=False),
        sa.Column('entry_id', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'return_id'],
                                ['sales_return.company_id', 'sales_return.id'],
                                name='fk_sales_return_line_return'),
        sa.ForeignKeyConstraint(['company_id', 'delivery_line_id'],
                                ['sales_delivery_line.company_id', 'sales_delivery_line.id'],
                                name='fk_sales_return_line_delivery_line'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_return_line_company_id'),
        sa.UniqueConstraint('return_id', 'line_no', name='uq_sales_return_line_no'),
        sa.CheckConstraint('line_no > 0', name='ck_sales_return_line_no'),
        sa.CheckConstraint(rate_check('qty'), name='ck_sales_return_line_qty'),
        sa.CheckConstraint(sign_check('cost', 'not_negative'), name='ck_sales_return_line_cost_sign'),
    )


def _triggers() -> None:
    for table in ('sales_price_list', 'sales_return', 'sales_return_line'):
        op.execute(f'CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} '
                   'FOR EACH ROW EXECUTE FUNCTION erpclaw_sales_refuse()')
        op.execute(f'CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} '
                   'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_sales_refuse()')
    op.execute('CREATE TRIGGER sales_item_price_no_change BEFORE DELETE OR UPDATE OF id, company_id, '
               'price_list_id, item_id ON sales_item_price FOR EACH ROW EXECUTE FUNCTION erpclaw_sales_refuse()')
    op.execute('CREATE TRIGGER sales_item_price_no_truncate BEFORE TRUNCATE ON sales_item_price '
               'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_sales_refuse()')
    op.execute('CREATE TRIGGER sales_customer_price_no_change BEFORE UPDATE OF id, company_id, customer_id '
               'ON sales_customer_price FOR EACH ROW EXECUTE FUNCTION erpclaw_sales_refuse()')
    op.execute('CREATE TRIGGER sales_customer_price_no_truncate BEFORE TRUNCATE ON sales_customer_price '
               'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_sales_refuse()')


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
    _tables()
    _triggers()
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.execute(_order_function(f"SET search_path = {schema}, pg_temp"))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
