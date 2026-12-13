"""The old system's number on a purchase order brought in at the move.

Revision ID: purchases_0008
Revises: purchases_0007
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_order` gains `import_ref` (nullable, up to 60 characters): the
  order's number in the old system, for an order brought in at the move.
  Orders already in the books keep none.
- The order rule replaces `erpclaw_purchase_order_update` and keeps each of
  its rules. It adds `import_ref` to the columns it watches and to the
  columns that never change, so the old number is written once at the
  insert: a change, also from none to a value, is refused with the words of
  the other fixed columns.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'purchases_0008'
down_revision = 'purchases_0007'
branch_labels = None
depends_on = None
creates = ()

ORDER_ALL = ("id", "company_id", "number", "supplier_id", "order_date", "delivery_date", "currency", "untaxed",
             "tax", "total", "payment_days", "terms_note", "delivery_note", "requester", "supplier_ref",
             "status", "revision", "sent_at", "confirmed_at", "confirmation_no", "closed_at",
             "cancelled_at", "operation_key", "created_at", "import_ref")
ORDER_FIXED = ("id", "company_id", "number", "supplier_id", "currency", "order_date", "created_at",
               "operation_key", "import_ref")
ORDER_ONCE = ("sent_at", "confirmed_at", "closed_at", "cancelled_at")


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def _order_function(path: str) -> str:
    once = " ".join(
        f"IF OLD.{c} IS NOT NULL AND NEW.{c} IS DISTINCT FROM OLD.{c} THEN "
        f"RAISE EXCEPTION 'purchase_order: {c} is set once'; END IF;"
        for c in ORDER_ONCE)
    return (
        f"CREATE OR REPLACE FUNCTION erpclaw_purchase_order_update() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF NOT ({_changed(ORDER_ALL)}) THEN RETURN NEW; END IF; "
        f"IF OLD.status = 'cancelled' THEN "
        f"RAISE EXCEPTION 'purchase_order: a cancelled order never changes again'; END IF; "
        f"IF OLD.closed_at IS NOT NULL THEN "
        f"RAISE EXCEPTION 'purchase_order: an order with a close date never changes again'; END IF; "
        f"IF {_changed(ORDER_FIXED)} THEN "
        f"RAISE EXCEPTION 'purchase_order: number, supplier, currency, order date and the audit columns "
        f"never change'; END IF; "
        f"{once} "
        f"IF NEW.revision < OLD.revision THEN "
        f"RAISE EXCEPTION 'purchase_order: revision only grows'; END IF; "
        f"IF NEW.status = 'cancelled' AND OLD.status NOT IN ('submitted','sent','confirmed') THEN "
        f"RAISE EXCEPTION 'purchase_order: cancelled only from submitted, sent or confirmed'; END IF; "
        f"RETURN NEW; END $$")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column('purchase_order', sa.Column('import_ref', sa.String(length=60), nullable=True))
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.execute(_order_function(f"SET search_path = {schema}, pg_temp"))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
