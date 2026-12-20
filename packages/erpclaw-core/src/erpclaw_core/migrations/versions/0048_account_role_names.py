"""Allow an account type named by an app's declared role.

Revision ID: 0048
Revises: 0047
Data class: schema

The account writers check the role declaration, root and normal side. The
downgrade restores the previous list and fails if an account holds a role
outside that list.
"""
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

_OLD_TYPES = (
    "receivable", "payable", "bank", "rounding", "retained_earnings", "income",
    "stock", "cost_of_goods_sold", "stock_received_not_billed", "sales_returns",
    "exchange_gain_loss_realised", "exchange_gain_loss_unrealised", "opening_balance",
    "stock_adjustment", "stock_write_off", "cash", "fixed_asset", "depreciation",
    "accumulated_depreciation", "purchase_price_variance", "standard_cost_variance",
    "credit_card", "opening_clearing", "suspense", "provider_clearing", "provider_fees",
    "provider_chargebacks",
)


def upgrade() -> None:
    op.drop_constraint("ck_account_type", "account", type_="check")
    op.create_check_constraint("ck_account_type", "account",
                               "account_type is null or account_type ~ '^[a-z][a-z0-9_]{1,39}$'")

    op.create_foreign_key("ck_account_type_declared", "account", "account_role", ["account_type"], ["name"])


def downgrade() -> None:
    op.drop_constraint("ck_account_type_declared", "account", type_="foreignkey")
    roles = ", ".join(f"'{role}'" for role in _OLD_TYPES)
    op.drop_constraint("ck_account_type", "account", type_="check")
    op.create_check_constraint("ck_account_type", "account", f"account_type is null or account_type in ({roles})")
