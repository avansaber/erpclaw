"""A quote line says whether the customer's price list gave its rate.

Revision ID: sq_0004
Revises: sq_0003
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_estimate_line` gains `listed` (nullable, up to 3 characters): "yes" when the customer's price list gave the
  rate of the line, "no" when the rate was said or is the item's own, and empty on every line made before this
  revision. No old line is filled in: the books never knew where an old rate came from, and the invoice of an old
  quote says which reading it took.
- One check, so `listed` holds only "yes", "no" or nothing.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sq_0004'
down_revision = 'sq_0003'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("sales_estimate_line", sa.Column("listed", sa.String(length=3), nullable=True))
    op.create_check_constraint("ck_sales_estimate_line_listed", "sales_estimate_line",
                               "listed IS NULL OR listed IN ('yes', 'no')")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
