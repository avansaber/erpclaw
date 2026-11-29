"""Ground chart: six accounts and four account types.

Revision ID: 0026
Revises: 0025
Data class: schema and backfill

Downgrade is refused because this revision holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None

# The checks as this revision makes them, written out so a later change to the models never changes this revision.
ROLE_SIDES = (
    ("stock", "asset", "debit"),
    ("cost_of_goods_sold", "expense", "debit"),
    ("stock_received_not_billed", "liability", "credit"),
    ("sales_returns", "income", "debit"),
    ("exchange_gain_loss_realised", "expense", "debit"),
    ("exchange_gain_loss_unrealised", "expense", "debit"),
    ("opening_balance", "equity", "credit"),
    ("stock_adjustment", "expense", "debit"),
    ("stock_write_off", "expense", "debit"),
    ("cash", "asset", "debit"),
    ("fixed_asset", "asset", "debit"),
    ("depreciation", "expense", "debit"),
    ("accumulated_depreciation", "asset", "credit"),
)
ACCOUNT_TYPES = ("receivable", "payable", "bank", "rounding", "retained_earnings", "income",
                 *(role for role, _, _ in ROLE_SIDES))

# number, name, root, parent number, normal side (raw SQL has no column default, and the column is not null)
CHART = (
    ("4120", "Discounts Given", "income", "4000", "debit"),
    ("6830", "Bad Debt Expense", "expense", "6000", "debit"),
    ("6100", "Rent", "expense", "6000", "debit"),
    ("6200", "Electricity", "expense", "6000", "debit"),
    ("6210", "Phone", "expense", "6000", "debit"),
    ("6300", "Office Supplies", "expense", "6000", "debit"),
)


def _quoted(values) -> str:
    return ",".join(f"'{v}'" for v in values)


def upgrade() -> None:
    for number, name, root, parent, side in CHART:
        # Every company that has the parent and does not already hold the number: a company that holds it
        # keeps its own account.
        op.execute(sa.text(
            "INSERT INTO account (id, company_id, number, name, root_type, account_type, is_group, parent_id, "
            "frozen, normal_side) SELECT gen_random_uuid()::text, c.id, :number, :name, :root, NULL, false, p.id, "
            "false, :side FROM company c JOIN account p ON p.company_id = c.id AND p.number = :parent "
            "WHERE NOT EXISTS (SELECT 1 FROM account a WHERE a.company_id = c.id AND a.number = :number)").bindparams(
                number=number, name=name, root=root, parent=parent, side=side))
    op.drop_constraint('ck_account_type', 'account', type_='check')
    op.create_check_constraint('ck_account_type', 'account',
                               f"account_type is null or account_type in ({_quoted(ACCOUNT_TYPES)})")
    op.drop_constraint('ck_account_role_side', 'account', type_='check')
    op.create_check_constraint(
        'ck_account_role_side', 'account',
        f"account_type is null or account_type not in ({_quoted(r for r, _, _ in ROLE_SIDES)}) or "
        + " or ".join(f"(account_type = '{role}' and root_type = '{root}' and normal_side = '{side}')"
                      for role, root, side in ROLE_SIDES))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
