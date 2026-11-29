"""Stock scale checks rebuilt for the full currency list.

Revision ID: stock_0004
Revises: stock_0003
Data class: schema

Drops and recreates each stock value scale check with the same name and the
widened SQL from db.scale_check (core 0028 seeds the currency table).
No downgrade: it holds books.
"""
from alembic import op

from erpclaw_core.db import scale_check

revision = "stock_0004"
down_revision = "stock_0003"
branch_labels = None
depends_on = None
creates = ()

# (table, check name, amount column, currency column)
CHECKS = [
    ("stock_head", "ck_stock_head_value_scale", "value", "currency"),
    ("stock_ledger_entry", "ck_stock_ledger_entry_value_scale", "value", "currency"),
    ("stock_ledger_entry", "ck_stock_ledger_entry_value_after_scale", "value_after", "currency"),
    ("stock_layer", "ck_stock_layer_value_scale", "value", "currency"),
    ("stock_layer_take", "ck_stock_layer_take_value_scale", "value", "currency"),
    ("stock_voucher_line", "ck_stock_voucher_line_value_scale", "value", "currency"),
]


def upgrade() -> None:
    for table, name, column, currency_column in CHECKS:
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, scale_check(column, currency_column))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
