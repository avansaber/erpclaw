"""A purchase order line keeps its taxes.

Revision ID: purchases_0011
Revises: purchases_0010
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_order_line` gains `taxes` (nullable): the ids of the line's tax
  rates as JSON text, "[]" for none; and `untaxed` (nullable): the line's
  amount less the taxes included in its price. Both change with the order, so
  the line update trigger, which names the columns that never change, leaves
  them free.
Existing lines hold nothing there, so no row changes. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'purchases_0011'
down_revision = 'purchases_0010'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("purchase_order_line", sa.Column("taxes", sa.Text(), nullable=True))
    op.add_column("purchase_order_line", sa.Column("untaxed", sa.String(length=40), nullable=True))
    op.create_check_constraint("ck_purchase_order_line_untaxed_scale", "purchase_order_line",
                               scale_check("untaxed", "currency"))
    op.create_check_constraint("ck_purchase_order_line_untaxed_sign", "purchase_order_line",
                               sign_check("untaxed", "not_negative"))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
