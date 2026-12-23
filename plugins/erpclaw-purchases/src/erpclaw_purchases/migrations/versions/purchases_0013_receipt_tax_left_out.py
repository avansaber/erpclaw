"""A receipt line keeps the tax its value leaves out.

Revision ID: purchases_0013
Revises: purchases_0012
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_receipt_line` gains `tax_left_out` (nullable, money, not below
  zero): the taxes in the order's price that the line's value leaves out.
Existing lines hold nothing there: their value holds the full price, as it
did. No row changes. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'purchases_0013'
down_revision = 'purchases_0012'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("purchase_receipt_line", sa.Column("tax_left_out", sa.String(length=40), nullable=True))
    op.create_check_constraint("ck_purchase_receipt_line_tax_left_out_scale", "purchase_receipt_line",
                               scale_check("tax_left_out", "currency"))
    op.create_check_constraint("ck_purchase_receipt_line_tax_left_out_sign", "purchase_receipt_line",
                               sign_check("tax_left_out", "not_negative"))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
