"""The outside order id on the invoice.

Revision ID: sales_0023
Revises: sales_0022
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_invoice` gains `outside_order_id` (nullable, up to 60 characters): the id of the order another
  program took outside the books, when an invoice made for that program bills it. Every invoice so far has
  none.
- One unique key on (`company_id`, `outside_order_id`), so one company's books hold one invoice per outside
  order; an invoice with no outside order id is never held by it.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0023'
down_revision = 'sales_0022'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("sales_invoice", sa.Column("outside_order_id", sa.String(length=60), nullable=True))
    op.create_unique_constraint("uq_sales_invoice_outside_order", "sales_invoice",
                                ["company_id", "outside_order_id"])


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
