"""The 3.x core schema: roles as data, chart rows, units, records, logo, hold.

Revision ID: 0040
Revises: 0039
Data class: schema and backfill

What it changes:
- `account_role` (new): every account role with its root, side and owner; seeded with core's 27 roles
  (the 19 the checks knew, 5 for the chart rows below, 3 for payment providers). `account`'s two role
  checks widen to the same 27.
- `account` rows: 5220, 5240, 2180, 1910, 1920 with their roles, one set per company where the
  number is free; a taken number keeps the owner's account and the role stays unset.
- `uom` (new) with one base row per distinct `item.unit` text of each company; `item` gains
  `purchase_unit`, `sales_unit`, `catch_weight`, `code`, `status`, `replaced_by`, `lot_tracked`,
  `lot_required_on`, `serial_tracked`, `shelf_life_days`, `min_shelf_life_days`.
- `party` gains `code`, `phone`, `tax_number`, `currency`, `payment_days`, `on_hold`, `hold_until`.
- `company` gains `logo_sha256`, `logo_media_type` (the documents hub).
- `ck_attachment_voucher` is dropped: every declared document may carry files.
- `supplier_payable` gains `on_hold`: a held bill's posting stays, only payment waits. The row
  guard (revision 0033's function) admits the new column.

Downgrade: removes the added tables, columns, rows and checks, restores the two role checks, the
attachment check and revision 0033's guard function as revision 0039 had them. Account rows that carry
one of the 8 new roles are removed (they can only have been made after this upgrade); the downgrade
fails while one of them has postings.
"""
from alembic import op
import sqlalchemy as sa

revision = '0040'
down_revision = '0039'
branch_labels = None
depends_on = None
creates = ("account_role", "uom")

# The checks as this revision makes them, written out so a later change to the models never changes this revision.
OLD_ROLE_SIDES = (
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
OLD_ACCOUNT_TYPES = ("receivable", "payable", "bank", "rounding", "retained_earnings", "income",
                     *(role for role, _, _ in OLD_ROLE_SIDES))
NEW_ROLE_SIDES = OLD_ROLE_SIDES + (
    ("purchase_price_variance", "expense", "debit"),
    ("standard_cost_variance", "expense", "debit"),
    ("credit_card", "liability", "credit"),
    ("opening_clearing", "asset", "debit"),
    ("suspense", "asset", "debit"),
    ("provider_clearing", "asset", "debit"),
    ("provider_fees", "expense", "debit"),
    ("provider_chargebacks", "expense", "debit"),
)
NEW_ACCOUNT_TYPES = ("receivable", "payable", "bank", "rounding", "retained_earnings", "income",
                     *(role for role, _, _ in NEW_ROLE_SIDES))
NEW_ROLES = tuple(role for role, _, _ in NEW_ROLE_SIDES[len(OLD_ROLE_SIDES):])

# name, root, side for the role seed; the six older roles take any root and side
ROLE_SEED = (("receivable", None, None), ("payable", None, None), ("bank", None, None),
             ("rounding", None, None), ("retained_earnings", None, None), ("income", None, None),
             *NEW_ROLE_SIDES)

# number, name, root, parent number, role, normal side
CHART = (
    ("5220", "Purchase Price Variance", "expense", "5000", "purchase_price_variance", "debit"),
    ("5240", "Standard Cost Variance", "expense", "5000", "standard_cost_variance", "debit"),
    ("2180", "Credit Card Payable", "liability", "2000", "credit_card", "credit"),
    ("1910", "Temporary Opening", "asset", "1000", "opening_clearing", "debit"),
    ("1920", "Suspense", "asset", "1000", "suspense", "debit"),
)

ATTACHMENT_VOUCHERS = "voucher_type in ('sales_invoice','sales_estimate','sales_recurring')"
UOM_FACTOR = "factor ~ '^(0|[1-9][0-9]*)(\\.[0-9]{1,6})?$' AND factor ~ '[1-9]'"

# Revision 0033's payable row guard is reinstalled by upgrade() (admitting `on_hold`)
# and by downgrade() (as revision 0039 has it), each as one op.execute literal.


def _quoted(values) -> str:
    return ",".join(f"'{v}'" for v in values)


def _type_check(account_types) -> str:
    return f"account_type is null or account_type in ({_quoted(account_types)})"


def _side_check(role_sides) -> str:
    return (f"account_type is null or account_type not in ({_quoted(r for r, _, _ in role_sides)}) or "
            + " or ".join(f"(account_type = '{role}' and root_type = '{root}' and normal_side = '{side}')"
                          for role, root, side in role_sides))


def upgrade() -> None:
    op.create_table(
        "account_role",
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("root_type", sa.String(length=10), nullable=True),
        sa.Column("normal_side", sa.String(length=6), nullable=True),
        sa.Column("owner", sa.String(length=60), nullable=False),
        sa.PrimaryKeyConstraint("name"),
        sa.CheckConstraint("root_type in ('asset','liability','equity','income','expense')",
                           name="ck_account_role_root"),
        sa.CheckConstraint("normal_side in ('debit','credit')", name="ck_account_role_side"),
        sa.CheckConstraint("(root_type is null) = (normal_side is null)", name="ck_account_role_root_side_pair"),
    )
    op.get_bind().execute(sa.text("INSERT INTO account_role (name, root_type, normal_side, owner) "
                                  "VALUES (:name, :root, :side, 'core')"),
                            [{"name": name, "root": root, "side": side} for name, root, side in ROLE_SEED])
    op.drop_constraint("ck_account_type", "account", type_="check")
    op.create_check_constraint("ck_account_type", "account", _type_check(NEW_ACCOUNT_TYPES))
    op.drop_constraint("ck_account_role_side", "account", type_="check")
    op.create_check_constraint("ck_account_role_side", "account", _side_check(NEW_ROLE_SIDES))
    for number, name, root, parent, role, side in CHART:
        # Every company that has the parent group and does not already hold the number: a company that
        # holds it keeps its own account, and the role stays unset.
        op.execute(sa.text(
            "INSERT INTO account (id, company_id, number, name, root_type, account_type, is_group, parent_id, "
            "frozen, normal_side) SELECT gen_random_uuid()::text, c.id, :number, :name, :root, :role, false, "
            "p.id, false, :side FROM company c JOIN account p ON p.company_id = c.id AND p.number = :parent "
            "WHERE NOT EXISTS (SELECT 1 FROM account a WHERE a.company_id = c.id AND a.number = :number)"
        ).bindparams(number=number, name=name, root=root, parent=parent, role=role, side=side))
    op.create_table(
        "uom",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("company_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=20), nullable=False),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("factor", sa.String(length=40), nullable=False),
        sa.Column("rounding", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["company_id"], ["company.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "id", name="uq_uom_company_id"),
        sa.UniqueConstraint("company_id", "name", name="uq_uom_name"),
        sa.CheckConstraint(UOM_FACTOR, name="ck_uom_factor"),
    )
    # One base unit per distinct item unit text of each company, each in its own category.
    op.execute(sa.text("INSERT INTO uom (id, company_id, name, category, factor, rounding) "
                       "SELECT gen_random_uuid()::text, company_id, unit, unit, '1', 2 "
                       "FROM (SELECT DISTINCT company_id, unit FROM item) s"))
    op.add_column("item", sa.Column("purchase_unit", sa.String(length=20), nullable=True))
    op.add_column("item", sa.Column("sales_unit", sa.String(length=20), nullable=True))
    op.add_column("item", sa.Column("catch_weight", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("item", sa.Column("code", sa.String(length=40), nullable=True))
    op.add_column("item", sa.Column("status", sa.String(length=12), nullable=False, server_default="active"))
    op.add_column("item", sa.Column("replaced_by", sa.String(length=36), nullable=True))
    op.add_column("item", sa.Column("lot_tracked", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("item", sa.Column("lot_required_on", sa.String(length=8), nullable=False,
                                    server_default="none"))
    op.add_column("item", sa.Column("serial_tracked", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("item", sa.Column("shelf_life_days", sa.Integer(), nullable=True))
    op.add_column("item", sa.Column("min_shelf_life_days", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_item_replaced_by", "item", "item", ["company_id", "replaced_by"],
                          ["company_id", "id"])
    op.create_unique_constraint("uq_item_code", "item", ["company_id", "code"])
    op.create_check_constraint("ck_item_status", "item",
                               "status in ('active','blocked_buy','blocked_sale','blocked_all','discontinued')")
    op.create_check_constraint("ck_item_lot_required_on", "item",
                               "lot_required_on in ('receipt','issue','both','none')")
    op.add_column("party", sa.Column("code", sa.String(length=40), nullable=True))
    op.add_column("party", sa.Column("phone", sa.String(length=40), nullable=True))
    op.add_column("party", sa.Column("tax_number", sa.String(length=60), nullable=True))
    op.add_column("party", sa.Column("currency", sa.String(length=3), nullable=True))
    op.add_column("party", sa.Column("payment_days", sa.Integer(), nullable=True))
    op.add_column("party", sa.Column("on_hold", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("party", sa.Column("hold_until", sa.Date(), nullable=True))
    op.create_foreign_key("fk_party_currency", "party", "currency", ["currency"], ["code"])
    op.create_unique_constraint("uq_party_code", "party", ["company_id", "kind", "code"])
    op.create_check_constraint("ck_party_payment_days", "party",
                               "payment_days is null or payment_days between 0 and 365")
    op.add_column("company", sa.Column("logo_sha256", sa.String(length=64), nullable=True))
    op.add_column("company", sa.Column("logo_media_type", sa.String(length=100), nullable=True))
    op.create_check_constraint("ck_company_logo_sha256", "company",
                               "logo_sha256 is null or logo_sha256 ~ '^[0-9a-f]{64}$'")
    op.create_check_constraint("ck_company_logo_media_type", "company",
                               "logo_media_type is null or logo_media_type in ('image/png','image/jpeg')")
    op.create_check_constraint("ck_company_logo_pair", "company",
                               "(logo_sha256 is null) = (logo_media_type is null)")
    op.drop_constraint("ck_attachment_voucher", "attachment", type_="check")
    op.add_column("supplier_payable", sa.Column("on_hold", sa.Boolean(), nullable=False,
                                                server_default="false"))
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_supplier_payable_update() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "DECLARE n jsonb := to_jsonb(NEW); o jsonb := to_jsonb(OLD); BEGIN "
        "IF OLD.source_type = 'stock_goods_received' AND NEW.source_type = 'stock_goods_received' "
        "AND OLD.source_id = NEW.source_id AND OLD.status = 'open' AND NEW.status = 'open' "
        "AND OLD.source_number LIKE 'GR-%' AND NEW.source_number LIKE 'BILL-%' "
        "AND (n - 'source_number') IS NOT DISTINCT FROM (o - 'source_number') "
        "THEN RETURN NEW; END IF; "
        "n := n - 'outstanding' - 'functional_outstanding' - 'status' - 'on_hold'; "
        "o := o - 'outstanding' - 'functional_outstanding' - 'status' - 'on_hold'; "
        "IF n IS DISTINCT FROM o THEN RAISE EXCEPTION 'table %: only outstanding, functional_outstanding, "
        "status, on_hold may change', TG_TABLE_NAME; END IF; RETURN NEW; END $$")


def downgrade() -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_supplier_payable_update() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "DECLARE n jsonb := to_jsonb(NEW); o jsonb := to_jsonb(OLD); BEGIN "
        "IF OLD.source_type = 'stock_goods_received' AND NEW.source_type = 'stock_goods_received' "
        "AND OLD.source_id = NEW.source_id AND OLD.status = 'open' AND NEW.status = 'open' "
        "AND OLD.source_number LIKE 'GR-%' AND NEW.source_number LIKE 'BILL-%' "
        "AND (n - 'source_number') IS NOT DISTINCT FROM (o - 'source_number') "
        "THEN RETURN NEW; END IF; "
        "n := n - 'outstanding' - 'functional_outstanding' - 'status'; "
        "o := o - 'outstanding' - 'functional_outstanding' - 'status'; "
        "IF n IS DISTINCT FROM o THEN RAISE EXCEPTION 'table %: only outstanding, functional_outstanding, "
        "status may change', TG_TABLE_NAME; END IF; RETURN NEW; END $$")
    op.drop_column("supplier_payable", "on_hold")
    op.create_check_constraint("ck_attachment_voucher", "attachment", ATTACHMENT_VOUCHERS)
    op.drop_constraint("ck_company_logo_pair", "company", type_="check")
    op.drop_constraint("ck_company_logo_media_type", "company", type_="check")
    op.drop_constraint("ck_company_logo_sha256", "company", type_="check")
    op.drop_column("company", "logo_media_type")
    op.drop_column("company", "logo_sha256")
    op.drop_constraint("ck_party_payment_days", "party", type_="check")
    op.drop_constraint("uq_party_code", "party", type_="unique")
    op.drop_constraint("fk_party_currency", "party", type_="foreignkey")
    op.drop_column("party", "hold_until")
    op.drop_column("party", "on_hold")
    op.drop_column("party", "payment_days")
    op.drop_column("party", "currency")
    op.drop_column("party", "tax_number")
    op.drop_column("party", "phone")
    op.drop_column("party", "code")
    op.drop_constraint("ck_item_lot_required_on", "item", type_="check")
    op.drop_constraint("ck_item_status", "item", type_="check")
    op.drop_constraint("uq_item_code", "item", type_="unique")
    op.drop_constraint("fk_item_replaced_by", "item", type_="foreignkey")
    op.drop_column("item", "min_shelf_life_days")
    op.drop_column("item", "shelf_life_days")
    op.drop_column("item", "serial_tracked")
    op.drop_column("item", "lot_required_on")
    op.drop_column("item", "lot_tracked")
    op.drop_column("item", "replaced_by")
    op.drop_column("item", "status")
    op.drop_column("item", "code")
    op.drop_column("item", "catch_weight")
    op.drop_column("item", "sales_unit")
    op.drop_column("item", "purchase_unit")
    op.drop_table("uom")
    # Rows that carry a new role can only have been made after the upgrade; they go before the old checks
    # return, since those checks would refuse them.
    op.execute(sa.text(f"DELETE FROM account WHERE account_type IN ({_quoted(NEW_ROLES)})"))
    op.drop_constraint("ck_account_role_side", "account", type_="check")
    op.create_check_constraint("ck_account_role_side", "account", _side_check(OLD_ROLE_SIDES))
    op.drop_constraint("ck_account_type", "account", type_="check")
    op.create_check_constraint("ck_account_type", "account", _type_check(OLD_ACCOUNT_TYPES))
    op.drop_table("account_role")
