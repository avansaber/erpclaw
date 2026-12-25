"""An order line says whether the customer's price list gave its rate.

Revision ID: sales_0025
Revises: sales_0024
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_order_line` gains `listed` (nullable, up to 3 characters): "yes" when the customer's price list gave the
  rate of the line, "no" when the rate was said or is the item's own, and empty on every line made before this
  revision. No old line is filled in: the books never knew where an old rate came from, and the invoice of an old
  order says which reading it took.
- One check, so `listed` holds only "yes", "no" or nothing.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0025'
down_revision = 'sales_0024'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("sales_order_line", sa.Column("listed", sa.String(length=3), nullable=True))
    op.create_check_constraint("ck_sales_order_line_listed", "sales_order_line",
                               "listed IS NULL OR listed IN ('yes', 'no')")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
