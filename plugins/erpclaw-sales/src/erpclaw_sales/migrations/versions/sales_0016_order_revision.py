"""Order revisions, cancel, discount, ship-to and the address kind.

Revision ID: sales_0016
Revises: sales_0015
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_order` gains `revision` (the live revision, 1 and up), `cancelled_at`
  (the day a cancel was approved), `ship_to_address_id` (the shipping address),
  `discount_percent` and `discount_amount` (the order discount, as the invoice
  holds it) and `import_ref` (the old system's order number). Its status may
  be `cancelled`.
- `sales_order_line` gains `revision` (the order revision the line belongs to;
  the live lines are the lines of the order's `revision`) and
  `delivered_before_move` (goods the old system delivered, 0 and up). Its line
  key becomes (order, revision, line).
- New `sales_order_revision`: the header a change replaced, so an old revision
  stays readable (the replaced revision, its delivery date, discount, total,
  ship-to and the change card's key). Insert only.
- `sales_customer_address` gains `kind` (`billing` or `shipping`). Its key
  becomes (company, customer, kind). Existing rows stay billing rows.
- The order rule replaces `erpclaw_sales_order_update` and keeps each of its
  rules (the forward moves, the frozen columns, the back case of a cancelled
  order invoice in the same transaction). It adds: `submitted` to `cancelled`
  with `cancelled_at` set once and no delivery, and a new revision
  (`revision` one higher with the replaced header stored first, while the
  status stays `submitted` and no delivery names the order). A `cancelled`
  order never changes again. A return that moves an order back stays refused
  here.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, scale_check, sign_check

revision = 'sales_0016'
down_revision = 'sales_0015'
branch_labels = None
depends_on = None
creates = ('sales_order_revision',)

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


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


def _qty0(column):
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{0,3}}[1-9])?$'"


def _order_columns() -> None:
    op.add_column('sales_order', sa.Column('revision', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('sales_order', sa.Column('cancelled_at', sa.Date(), nullable=True))
    op.add_column('sales_order', sa.Column('ship_to_address_id', sa.String(length=36), nullable=True))
    op.add_column('sales_order', sa.Column('discount_percent', sa.String(length=40), nullable=True))
    op.add_column('sales_order', sa.Column('discount_amount', sa.String(length=40), nullable=True))
    op.add_column('sales_order', sa.Column('import_ref', sa.String(length=60), nullable=True))
    op.create_check_constraint('ck_sales_order_revision', 'sales_order', 'revision >= 1')
    op.create_check_constraint('ck_sales_order_discount_amount_scale', 'sales_order',
                               scale_check('discount_amount', 'currency'))
    op.create_check_constraint('ck_sales_order_discount_amount_sign', 'sales_order',
                               sign_check('discount_amount', 'positive'))
    op.create_check_constraint('ck_sales_order_discount_percent_shape', 'sales_order',
                               rate_check('discount_percent'))
    op.create_check_constraint('ck_sales_order_discount_percent_range', 'sales_order',
                               'discount_percent::numeric < 100')
    op.create_foreign_key('fk_sales_order_ship_to', 'sales_order', 'sales_customer_address',
                          ['company_id', 'ship_to_address_id'], ['company_id', 'id'])
    op.drop_constraint('ck_sales_order_status', 'sales_order', type_='check')
    op.create_check_constraint('ck_sales_order_status', 'sales_order', ORDER_STATUSES)


def _line_columns() -> None:
    op.add_column('sales_order_line', sa.Column('revision', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('sales_order_line', sa.Column('delivered_before_move', sa.String(length=40), nullable=False,
                                                server_default='0'))
    op.create_check_constraint('ck_sales_order_line_revision', 'sales_order_line', 'revision >= 1')
    op.create_check_constraint('ck_sales_order_line_pre_move_shape', 'sales_order_line',
                               _qty0('delivered_before_move'))
    op.create_check_constraint('ck_sales_order_line_pre_move_sign', 'sales_order_line',
                               sign_check('delivered_before_move', 'not_negative'))
    op.drop_constraint('uq_sales_order_line_no', 'sales_order_line', type_='unique')
    op.create_unique_constraint('uq_sales_order_line_no', 'sales_order_line',
                                ['order_id', 'revision', 'line_no'])


def _address_kind() -> None:
    op.add_column('sales_customer_address', sa.Column('kind', sa.String(length=8), nullable=False,
                                                      server_default='billing'))
    op.create_check_constraint('ck_sales_customer_address_kind', 'sales_customer_address',
                               "kind in ('billing','shipping')")
    op.drop_constraint('uq_sales_customer_address_customer', 'sales_customer_address', type_='unique')
    op.create_unique_constraint('uq_sales_customer_address_customer', 'sales_customer_address',
                                ['company_id', 'customer_id', 'kind'])


def _revision_table() -> None:
    op.create_table(
        'sales_order_revision',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('order_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('delivery_date', sa.Date(), nullable=False),
        sa.Column('discount_percent', sa.String(length=40), nullable=True),
        sa.Column('discount_amount', sa.String(length=40), nullable=True),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('ship_to_address_id', sa.String(length=36), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'order_id', 'currency'],
                                ['sales_order.company_id', 'sales_order.id', 'sales_order.currency'],
                                name='fk_sales_order_revision_order'),
        sa.ForeignKeyConstraint(['company_id', 'ship_to_address_id'],
                                ['sales_customer_address.company_id', 'sales_customer_address.id'],
                                name='fk_sales_order_revision_ship_to'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_order_revision_company_id'),
        sa.UniqueConstraint('order_id', 'revision', name='uq_sales_order_revision_no'),
        sa.UniqueConstraint('operation_key', name='uq_sales_order_revision_operation_key'),
        sa.CheckConstraint('revision >= 1', name='ck_sales_order_revision_revision'),
        *_amount('sales_order_revision', 'total', 'positive'),
        *_amount('sales_order_revision', 'discount_amount', 'positive'),
        sa.CheckConstraint(rate_check('discount_percent'),
                           name='ck_sales_order_revision_discount_percent_shape'),
        sa.CheckConstraint('discount_percent::numeric < 100',
                           name='ck_sales_order_revision_discount_percent_range'),
    )
    op.execute('CREATE TRIGGER sales_order_revision_no_change BEFORE UPDATE OR DELETE ON sales_order_revision '
               'FOR EACH ROW EXECUTE FUNCTION erpclaw_sales_refuse()')
    op.execute('CREATE TRIGGER sales_order_revision_no_truncate BEFORE TRUNCATE ON sales_order_revision '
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
    IF EXISTS (SELECT 1 FROM sales_delivery WHERE company_id = NEW.company_id AND order_id = NEW.id) THEN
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
  IF NOT ({FORWARD} OR {BACK}) THEN
    RAISE EXCEPTION 'sales_order: only its status changes, and only forward';
  END IF;
  RETURN NEW;
END $$"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    _order_columns()
    _line_columns()
    _address_kind()
    _revision_table()
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.execute(_order_function(f"SET search_path = {schema}, pg_temp"))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
