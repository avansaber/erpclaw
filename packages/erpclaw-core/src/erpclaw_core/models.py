"""Core tables. Plugins declare their own tables on the same metadata, prefixed
with the plugin name, and never write core tables except through core services.

Ledger rows have no updated_at: they are written once and never changed.
"""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

from .db import APPEND, READ, Money, MoneyText, Runtime, metadata, rate_check, scale_check, sign_check

currency = Table(
    "currency",
    metadata,
    Column("code", String(3), primary_key=True),
    Column("name", String(60), nullable=False),
    Column("minor_units", Integer, nullable=False),
    CheckConstraint("minor_units between 0 and 4", name="ck_currency_minor_units"),
)

DATE_ORDERS = ("MDY", "DMY")

company = Table(
    "company",
    metadata,
    Column("id", String(36), primary_key=True),
    # name, currency and fiscal year start are null only while the company is pending (ck_company_ready)
    Column("name", String(200), nullable=True, unique=True),
    Column("functional_currency", String(3), ForeignKey("currency.code"), nullable=True),
    Column("fiscal_year_start_month", Integer, nullable=True, default=1),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # How the owner writes figure dates: month first (MDY) or day first (DMY); null when unset (then the date is
    # asked). Chosen by the owner, never inferred from the currency.
    Column("date_order", String(3), nullable=True),
    # pending: made by `init --own-books`, its business choices not made yet; ready: set up, those choices fixed
    Column("status", String(10), nullable=False, server_default="ready"),
    Column("time_zone", String(64), nullable=True),
    # the company profile for the documents (0038): address, contact and tax
    # number, all null until set_company_profile sets them
    Column("address_line1", String(200), nullable=True),
    Column("address_line2", String(200), nullable=True),
    Column("city", String(100), nullable=True),
    Column("postcode", String(20), nullable=True),
    Column("country", String(2), nullable=True),
    Column("email", String(200), nullable=True),
    Column("phone", String(40), nullable=True),
    Column("tax_number", String(60), nullable=True),
    # the logo for the documents (3.x): content hash plus media type, both null until set_company_logo sets them;
    # the bytes live in the file store, content-addressed by the hash
    Column("logo_sha256", String(64), nullable=True),
    Column("logo_media_type", String(100), nullable=True),
    CheckConstraint("fiscal_year_start_month between 1 and 12", name="ck_company_fy_month"),
    CheckConstraint("date_order in ('MDY','DMY')", name="ck_company_date_order"),
    UniqueConstraint("id", "functional_currency", name="uq_company_functional_currency"),
    CheckConstraint("status in ('pending','ready')", name="ck_company_status"),
    CheckConstraint("status = 'pending' or (name is not null and functional_currency is not null "
                    "and fiscal_year_start_month is not null)", name="ck_company_ready"),
    CheckConstraint("logo_sha256 is null or logo_sha256 ~ '^[0-9a-f]{64}$'", name="ck_company_logo_sha256"),
    CheckConstraint("logo_media_type is null or logo_media_type in ('image/png','image/jpeg')",
                    name="ck_company_logo_media_type"),
    CheckConstraint("(logo_sha256 is null) = (logo_media_type is null)", name="ck_company_logo_pair"),
)


def _company_fk(cols: list[str], table: str, name: str) -> ForeignKeyConstraint:
    """A reference that cannot cross companies: (company_id, x_id) -> (company_id, id)."""
    return ForeignKeyConstraint(["company_id", *cols], [f"{table}.company_id", f"{table}.id"], name=name)


fiscal_year = Table(
    "fiscal_year",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("label", Integer, nullable=False),
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=False),
    Column("status", String(10), nullable=False, default="open"),
    UniqueConstraint("company_id", "id", name="uq_fiscal_year_company_id"),
    UniqueConstraint("company_id", "label", name="uq_fiscal_year_label"),
    CheckConstraint("end_date > start_date", name="ck_fiscal_year_dates"),
    CheckConstraint("status in ('open','closed')", name="ck_fiscal_year_status"),
)

fiscal_period = Table(
    "fiscal_period",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("fiscal_year_id", String(36), nullable=False),
    Column("period_no", Integer, nullable=False),
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=False),
    Column("status", String(10), nullable=False, default="open"),
    _company_fk(["fiscal_year_id"], "fiscal_year", "fk_period_year"),
    UniqueConstraint("company_id", "id", name="uq_fiscal_period_company_id"),
    UniqueConstraint("company_id", "fiscal_year_id", "period_no", name="uq_fiscal_period_no"),
    CheckConstraint("period_no between 1 and 12", name="ck_period_no"),
    CheckConstraint("end_date >= start_date", name="ck_period_dates"),
    CheckConstraint("status in ('open','locked','closed')", name="ck_period_status"),
)

DEBIT_ROOTS = ("asset", "expense")  # an account of these roots is debit-normal unless it says otherwise

# The roles the stock and exchange postings find accounts by, each fixed to its root type and normal side. The
# older roles below take any root and side.
ROLE_SIDES = {
    "stock": ("asset", "debit"),
    "cost_of_goods_sold": ("expense", "debit"),
    "stock_received_not_billed": ("liability", "credit"),  # owed to the supplier for goods received, not billed
    "sales_returns": ("income", "debit"),  # a contra-income account
    "exchange_gain_loss_realised": ("expense", "debit"),
    "exchange_gain_loss_unrealised": ("expense", "debit"),
    "opening_balance": ("equity", "credit"),  # opening stock's offset
    "stock_adjustment": ("expense", "debit"),  # a count's gain or loss
    "stock_write_off": ("expense", "debit"),  # a write-off
    "cash": ("asset", "debit"),
    "fixed_asset": ("asset", "debit"),
    "depreciation": ("expense", "debit"),
    "accumulated_depreciation": ("asset", "credit"),  # a contra-asset account
    # chart rows: the two variance accounts, one card account per card, opening clearing, suspense
    "purchase_price_variance": ("expense", "debit"),
    "standard_cost_variance": ("expense", "debit"),
    "credit_card": ("liability", "credit"),
    "opening_clearing": ("asset", "debit"),
    "suspense": ("asset", "debit"),
    # one clearing account per payment provider, the provider's fees, lost disputes
    "provider_clearing": ("asset", "debit"),
    "provider_fees": ("expense", "debit"),
    "provider_chargebacks": ("expense", "debit"),
}
ACCOUNT_TYPES = ("receivable", "payable", "bank", "rounding", "retained_earnings", "income", *ROLE_SIDES)


def _quoted(values) -> str:
    return ",".join(f"'{v}'" for v in values)


def _side_of_root(context) -> str:
    """The normal side of a row that leaves it out, from that row's own root type."""
    return "debit" if context.get_current_parameters().get("root_type") in DEBIT_ROOTS else "credit"


account = Table(
    "account",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(20), nullable=False),
    Column("name", String(200), nullable=False),
    Column("root_type", String(10), nullable=False),
    Column("account_type", String(40), ForeignKey("account_role.name", name="ck_account_type_declared"), nullable=True),
    Column("is_group", Boolean, nullable=False, default=False),
    Column("parent_id", String(36), nullable=True),
    Column("frozen", Boolean, nullable=False, default=False),
    Column("normal_side", String(6), nullable=False, default=_side_of_root),
    Column("merged_into_id", String(36), nullable=True),  # the live account a merged (frozen) account points at
    _company_fk(["parent_id"], "account", "fk_account_parent"),
    _company_fk(["merged_into_id"], "account", "fk_account_merged_into"),
    UniqueConstraint("company_id", "id", name="uq_account_company_id"),
    UniqueConstraint("company_id", "number", name="uq_account_number"),
    CheckConstraint("root_type in ('asset','liability','equity','income','expense')", name="ck_root_type"),
    CheckConstraint("account_type is null or account_type ~ '^[a-z][a-z0-9_]{1,39}$'", name="ck_account_type"),
    CheckConstraint("normal_side in ('debit','credit')", name="ck_account_normal_side"),
    CheckConstraint(f"account_type is null or account_type not in ({_quoted(ROLE_SIDES)}) or "
                    + " or ".join(f"(account_type = '{role}' and root_type = '{root}' and normal_side = '{side}')"
                                  for role, (root, side) in ROLE_SIDES.items()), name="ck_account_role_side"),
)

# The account roles as data: each role has one owner, the plugin that declares it (`core` for
# the built-ins, seeded by the 3.x core-schema revision). A null root and side mean the role takes any root
# and side (the older six roles); every other role fixes both.
account_role = Table(
    "account_role",
    metadata,
    Column("name", String(40), primary_key=True),
    Column("root_type", String(10), nullable=True),
    Column("normal_side", String(6), nullable=True),
    Column("owner", String(60), nullable=False),
    CheckConstraint("root_type in ('asset','liability','equity','income','expense')", name="ck_account_role_root"),
    CheckConstraint("normal_side in ('debit','credit')", name="ck_account_role_side"),
    CheckConstraint("(root_type is null) = (normal_side is null)", name="ck_account_role_root_side_pair"),
)

party = Table(
    "party",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("kind", String(10), nullable=False),
    Column("name", String(200), nullable=False),
    Column("email", String(200), nullable=True),
    Column("city", String(100), nullable=True),
    Column("city_key", Text, nullable=True),  # textkey.text_key(city): a case-insensitive city match compares this
    # the supplier record: identity and posting defaults, read by every plugin from this one table
    Column("code", String(40), nullable=True),
    Column("phone", String(40), nullable=True),
    Column("tax_number", String(60), nullable=True),  # stored as typed, no format check
    Column("currency", String(3), nullable=True),
    Column("payment_days", Integer, nullable=True),  # net days; null means 30; on customers too
    Column("on_hold", Boolean, nullable=False, default=False, server_default="false"),
    Column("hold_until", Date, nullable=True),  # buying is blocked until this date passes
    ForeignKeyConstraint(["currency"], ["currency.code"], name="fk_party_currency"),
    UniqueConstraint("company_id", "id", name="uq_party_company_id"),
    UniqueConstraint("company_id", "kind", "name", name="uq_party_name"),
    UniqueConstraint("company_id", "kind", "code", name="uq_party_code"),
    CheckConstraint("kind in ('customer','supplier')", name="ck_party_kind"),
    CheckConstraint("(city is null) = (city_key is null)", name="ck_party_city_key"),
    CheckConstraint("payment_days is null or payment_days between 0 and 365", name="ck_party_payment_days"),
)

item = Table(  # rebuilt in revision 0004: a company key, the name per company, a canonical rate
    "item",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(200), nullable=False),
    Column("unit", String(20), nullable=False, default="unit"),
    Column("standard_rate", Money, nullable=False),
    # revision 0013: a service, or kept in stock; it moves only to stock (masters.mark_stock_item), never back
    Column("kind", String(8), nullable=False, default="service", server_default="service"),
    # units: `unit` stays the stock unit; a null buy or sell unit means the stock unit
    Column("purchase_unit", String(20), nullable=True),
    Column("sales_unit", String(20), nullable=True),
    Column("catch_weight", Boolean, nullable=False, default=False, server_default="false"),
    # the item record: code, status with its replacement, lot tracking with its shelf life
    Column("code", String(40), nullable=True),
    Column("status", String(12), nullable=False, default="active", server_default="active"),
    Column("replaced_by", String(36), nullable=True),
    Column("lot_tracked", Boolean, nullable=False, default=False, server_default="false"),
    Column("lot_required_on", String(8), nullable=False, default="none", server_default="none"),
    Column("serial_tracked", Boolean, nullable=False, default=False, server_default="false"),
    Column("shelf_life_days", Integer, nullable=True),
    Column("min_shelf_life_days", Integer, nullable=True),
    _company_fk(["replaced_by"], "item", "fk_item_replaced_by"),
    UniqueConstraint("company_id", "id", name="uq_item_company_id"),
    UniqueConstraint("company_id", "name", name="uq_item_name"),
    UniqueConstraint("company_id", "code", name="uq_item_code"),
    CheckConstraint(rate_check("standard_rate"), name="ck_item_rate"),
    CheckConstraint("kind in ('service','stock')", name="ck_item_kind"),
    CheckConstraint("status in ('active','blocked_buy','blocked_sale','blocked_all','discontinued')",
                    name="ck_item_status"),
    CheckConstraint("lot_required_on in ('receipt','issue','both','none')", name="ck_item_lot_required_on"),
)

# Units of measure: one master for sales, purchases and stock. Each row carries its factor to its
# category's base unit, so no pair table is needed; the base row of a category has factor 1.
uom = Table(
    "uom",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(20), nullable=False),
    Column("category", String(20), nullable=False),
    Column("factor", String(40), nullable=False),
    Column("rounding", Integer, nullable=False, default=2),
    UniqueConstraint("company_id", "id", name="uq_uom_company_id"),
    UniqueConstraint("company_id", "name", name="uq_uom_name"),
    CheckConstraint("factor ~ '^(0|[1-9][0-9]*)(\\.[0-9]{1,6})?$' AND factor ~ '[1-9]'", name="ck_uom_factor"),
)

posting_chain_head = Table(
    "posting_chain_head",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), primary_key=True),
    Column("last_seq", Integer, nullable=False, default=0),
    Column("last_hash", String(64), nullable=False),
)

posting = Table(
    "posting",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("voucher_type", String(40), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("memo", Text, nullable=True),
    Column("reverses_posting_id", String(36), nullable=True, unique=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("prev_hash", String(64), nullable=False),
    Column("hash", String(64), nullable=False),
    Column("hash_format", Integer, nullable=False),
    CheckConstraint("hash_format = 2", name="ck_posting_hash_format"),
    # general, or sub when the company's accounting is external
    Column("ledger", String(8), nullable=False, server_default="general"),
    _company_fk(["reverses_posting_id"], "posting", "fk_posting_reverses"),
    UniqueConstraint("company_id", "id", name="uq_posting_company_id"),
    UniqueConstraint("company_id", "seq", name="uq_posting_seq"),
    UniqueConstraint("company_id", "voucher_type", "voucher_id", name="uq_posting_voucher"),
    CheckConstraint("seq >= 1", name="ck_posting_seq"),
    CheckConstraint("ledger in ('general','sub')", name="ck_posting_ledger"),
)

dimension_set = Table(
    "dimension_set", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("content", Text, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_dimension_set_company_id"),
    UniqueConstraint("company_id", "digest", name="uq_dimension_set_digest"),
    CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_dimension_set_digest"),
    CheckConstraint("length(content) > 1", name="ck_dimension_set_content"),
)

dimension_type = Table(
    "dimension_type", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(40), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("code", String(10), nullable=True),
    UniqueConstraint("company_id", "id", name="uq_dimension_type_company_id"),
    UniqueConstraint("company_id", "name", name="uq_dimension_type_name"),
    UniqueConstraint("company_id", "code", name="uq_dimension_type_code"),
    CheckConstraint("code is null or code ~ '^[A-Za-z0-9][A-Za-z0-9.-]*$'", name="ck_dimension_type_code"),
)

dimension_value = Table(
    "dimension_value", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("type_id", String(36), nullable=False),
    Column("name", String(40), nullable=False),
    Column("frozen", Boolean, nullable=False, default=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("code", String(10), nullable=True),
    _company_fk(["type_id"], "dimension_type", "fk_dimension_value_type"),
    UniqueConstraint("company_id", "id", name="uq_dimension_value_company_id"),
    UniqueConstraint("company_id", "type_id", "name", name="uq_dimension_value_name"),
    UniqueConstraint("company_id", "type_id", "code", name="uq_dimension_value_code"),
    CheckConstraint("code is null or code ~ '^[A-Za-z0-9][A-Za-z0-9.-]*$'", name="ck_dimension_value_code"),
)

ledger_entry = Table(
    "ledger_entry",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("posting_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("party_id", String(36), nullable=True),
    Column("debit", MoneyText, nullable=False),
    Column("credit", MoneyText, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("rate", MoneyText, nullable=True),
    Column("functional_currency", String(3), nullable=False),
    Column("functional_debit", MoneyText, nullable=False),
    Column("functional_credit", MoneyText, nullable=False),
    Column("kind", String(10), nullable=False),
    Column("dimension_set_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "functional_currency"], ["company.id", "company.functional_currency"],
                         name="fk_entry_functional_currency"),
    _company_fk(["dimension_set_id"], "dimension_set", "fk_entry_dimension_set"),
    CheckConstraint("kind IN ('measured','clearing','adjustment')", name="ck_entry_kind"),
    CheckConstraint("(kind = 'adjustment' AND rate IS NULL) OR (kind <> 'adjustment' AND rate IS NOT NULL AND "
                    "rate ~ '^(0|[1-9][0-9]*)(\\.[0-9]{0,8}[1-9])?$' AND rate ~ '[1-9]')", name="ck_entry_rate"),
    CheckConstraint("(currency = functional_currency AND rate IS NOT NULL AND rate ~ '^1(\\.0+)?$' AND "
                    "kind = 'measured' AND functional_debit = debit AND functional_credit = credit) OR "
                    "(currency <> functional_currency AND kind = 'measured' AND "
                    "rate ~ '^(0|[1-9][0-9]*)(\\.[0-9]{0,8}[1-9])?$' AND rate ~ '[1-9]' AND "
                    "rate !~ '^1(\\.0+)?$' AND functional_debit not like '-%' AND functional_credit not like '-%' AND "
                    "((functional_debit ~ '[1-9]') <> (functional_credit ~ '[1-9]')))",
                    name="ck_entry_functional_v31"),
    *[CheckConstraint(scale_check(col, "functional_currency"), name=f"ck_entry_{col}_scale")
      for col in ("functional_debit", "functional_credit")],
    _company_fk(["posting_id"], "posting", "fk_entry_posting"),
    _company_fk(["account_id"], "account", "fk_entry_account"),
    _company_fk(["party_id"], "party", "fk_entry_party"),
    UniqueConstraint("posting_id", "line_no", name="uq_entry_line"),
    *[CheckConstraint(scale_check(col, "currency"), name=f"ck_entry_{col}_scale") for col in ("debit", "credit")],
    # Not negative, and exactly one side non-zero (a zero amount has no digit 1-9).
    CheckConstraint("debit not like '-%' and credit not like '-%' and "
                    "((debit ~ '[1-9]') <> (credit ~ '[1-9]'))", name="ck_entry_one_side"),
    Index("ix_ledger_entry_dimension", "company_id", "dimension_set_id"),
)

# Append-only: these refuse every UPDATE and DELETE.
APPEND_ONLY = ("posting", "ledger_entry", "dimension_set")

fiscal_year_close = Table(  # one row per closed year, written once by close_year
    "fiscal_year_close",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("fiscal_year_id", String(36), nullable=False),
    Column("closing_posting_id", String(36), nullable=True),  # none when every P&L balance was zero
    Column("closed_by", String(100), nullable=False),
    Column("closed_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("company_id", "fiscal_year_id", name="pk_fiscal_year_close"),
    _company_fk(["fiscal_year_id"], "fiscal_year", "fk_fiscal_year_close_year"),
    _company_fk(["closing_posting_id"], "posting", "fk_fiscal_year_close_posting"),
)

# --- the integration kernel ---------------

AREAS = ("accounting", "payroll", "hr", "stock", "crm")

system_of_record = Table(
    "system_of_record",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("area", String(20), nullable=False),
    Column("mode", String(10), nullable=False),
    Column("external_system", String(60), nullable=True),
    Column("set_at", DateTime(timezone=True), nullable=False),
    Column("set_by", String(100), nullable=False),
    PrimaryKeyConstraint("company_id", "area", name="pk_system_of_record"),
    CheckConstraint("area in ('accounting','payroll','hr','stock','crm')", name="ck_sor_area"),
    CheckConstraint("(mode = 'native' and external_system is null) or "
                    "(mode = 'external' and external_system is not null)", name="ck_sor_mode"),
)

external_ref = Table(
    "external_ref",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("external_system", String(60), nullable=False),
    Column("object_type", String(40), nullable=False),
    Column("local_id", String(36), nullable=False),
    Column("external_id", String(200), nullable=False),
    Column("last_synced_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("company_id", "external_system", "object_type", "local_id", name="uq_external_ref_local"),
    UniqueConstraint("company_id", "external_system", "object_type", "external_id", name="uq_external_ref_external"),
)

account_map = Table(
    "account_map",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("external_system", String(60), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("external_code", String(100), nullable=False),
    _company_fk(["account_id"], "account", "fk_account_map_account"),
    UniqueConstraint("company_id", "external_system", "account_id", name="uq_account_map"),
)

sync_payload = Table(
    "sync_payload",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("body", Text, nullable=False),
    PrimaryKeyConstraint("company_id", "digest", name="pk_sync_payload"),
)

sync_journal = Table(
    "sync_journal",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("external_system", String(60), nullable=False),
    Column("direction", String(3), nullable=False),
    Column("object_type", String(40), nullable=False),
    Column("local_id", String(36), nullable=True),
    Column("external_id", String(200), nullable=True),
    Column("operation_key", String(120), nullable=True),
    Column("record_identity", String(240), nullable=False),
    Column("payload_digest", String(64), nullable=False),
    Column("status", String(10), nullable=False),
    Column("attempt_id", String(36), nullable=True),
    Column("at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "payload_digest"], ["sync_payload.company_id", "sync_payload.digest"],
                         name="fk_sync_journal_payload"),
    UniqueConstraint("company_id", "external_system", "direction", "object_type", "record_identity",
                     "payload_digest", name="uq_sync_journal_exchange"),
    CheckConstraint("direction in ('in','out')", name="ck_sync_direction"),
    CheckConstraint("status in ('staged','approved','sent','confirmed','unknown','conflict','failed')",
                    name="ck_sync_status"),
)

number_series = Table(
    "number_series",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), primary_key=True),
    Column("series", String(20), primary_key=True),
    Column("fiscal_year", Integer, primary_key=True),
    Column("next_value", Integer, nullable=False),
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("actor", String(100), nullable=False),
    Column("action", String(100), nullable=False),
    Column("document_type", String(40), nullable=True),
    Column("document_id", String(36), nullable=True),
    Column("approval_id", String(36), nullable=True),
    Column("detail", Text, nullable=True),
)

policy_limit = Table(  # the owner's posting limit: one routine limit per company, in the books' currency
    "policy_limit",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), primary_key=True),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("routine_limit", MoneyText, nullable=False),
    Column("set_by", String(100), nullable=False),
    Column("set_at", DateTime(timezone=True), nullable=False),
    Column("operation_key", String(36), nullable=False),
    CheckConstraint(scale_check("routine_limit", "currency"), name="ck_policy_limit_routine_limit_scale"),
    CheckConstraint(sign_check("routine_limit", "not_negative"), name="ck_policy_limit_routine_limit_sign"),
)

PERMISSIONS = ("view", "draft", "approve", "post", "reverse", "close_period", "export", "administer_users",
               "install_plugins", "manage_secrets")  # the engine's named operations
CARD_STATUS = ("pending", "approved", "consumed", "declined", "expired", "superseded", "invalidated")

principal = Table(  # who may act; only a SHA-256 of the API token is kept
    "principal",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("name", String(100), nullable=False),
    Column("kind", String(10), nullable=False),
    Column("disabled", Boolean, nullable=False),
    Column("grants_version", Integer, nullable=False),
    Column("token_sha256", String(64), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("kind in ('person')", name="ck_principal_kind"),
    CheckConstraint("grants_version >= 1", name="ck_principal_grants_version"),
    UniqueConstraint("name", name="uq_principal_name"),
    UniqueConstraint("token_sha256", name="uq_principal_token"),
)

principal_sign_in = Table(  # only the code's hash, never the bearer code
    "principal_sign_in",
    metadata,
    Column("code_sha256", String(64), primary_key=True),
    Column("principal_id", String(36), ForeignKey("principal.id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=True),
    Column("created_by", String(100), nullable=False),
    Column("run_id", String(32), nullable=True),
    PrimaryKeyConstraint("code_sha256", name="pk_principal_sign_in"),
    CheckConstraint("expires_at > created_at", name="ck_principal_sign_in_expiry"),
)

principal_session = Table(  # only the session secret's hash
    "principal_session",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("secret_sha256", String(64), nullable=False),
    Column("principal_id", String(36), ForeignKey("principal.id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    Column("idle_expires_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    Column("ended_why", String(20), nullable=True),
    Column("user_agent", String(200), nullable=True),
    PrimaryKeyConstraint("id", name="pk_principal_session"),
    UniqueConstraint("secret_sha256", name="uq_principal_session_secret"),
    CheckConstraint("ended_why is null or ended_why in "
                    "('sign_out','expired','disabled','restored','engine_start','sign_out_all')",
                    name="ck_principal_session_end_reason"),
    CheckConstraint("(ended_at is null) = (ended_why is null)", name="ck_principal_session_end_pair"),
    CheckConstraint("idle_expires_at <= expires_at", name="ck_principal_session_idle"),
)

principal_grant = Table(  # a permission on one company; there is no global grant
    "principal_grant",
    metadata,
    Column("principal_id", String(36), ForeignKey("principal.id"), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), primary_key=True),
    Column("permission", String(20), primary_key=True),
    CheckConstraint("permission in (" + ", ".join(repr(p) for p in PERMISSIONS) + ")",
                    name="ck_principal_grant_permission"),
)

approval = Table(  # the card: bound by its digest to everything it was built from
    "approval",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("principal_id", String(36), ForeignKey("principal.id", name="approval_r5_principal_id_fkey"),
           nullable=False),
    Column("company_id", String(36), ForeignKey("company.id", name="approval_r5_company_id_fkey"),
           nullable=False),
    Column("conversation_id", String(36), nullable=True),
    Column("contract", String(100), nullable=False),
    Column("contract_version", String(20), nullable=False),
    Column("policy_version", Integer, nullable=False),
    Column("impl_version", String(120), nullable=False),
    Column("args_json", Text, nullable=False),
    Column("read_set_json", Text, nullable=False),
    Column("card_json", Text, nullable=False),
    Column("nonce", String(32), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("status", String(12), nullable=False),
    Column("operation_key", String(36), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=True),
    Column("approved_by", String(36), ForeignKey("principal.id", name="approval_r5_approved_by_fkey"),
           nullable=True),
    Column("approver_grants_version", Integer, nullable=True),
    Column("decision_json", Text, nullable=True),  # what ended it without a commit, returned on a repeat
    Column("request_card_token", String(64), nullable=True),  # the turn's request that made it; never updated
    # a card parked for another person: it lives the waiting life and stays outside its conversation's one
    # pending card; set when the card is made, never updated
    Column("parked", Boolean, nullable=False, default=False, server_default=text("false")),
    CheckConstraint("status in (" + ", ".join(repr(x) for x in CARD_STATUS) + ")", name="ck_approval_status"),
    UniqueConstraint("operation_key", name="uq_approval_operation_key"),
    Index("uq_approval_one_pending", "conversation_id", unique=True,  # one pending card per conversation
          postgresql_where=text("status = 'pending' AND conversation_id IS NOT NULL AND NOT parked")),
)

conversation_fence = Table(  # which turn of a conversation may make or approve a card
    "conversation_fence",
    metadata,
    Column("conversation_id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("generation", Integer, nullable=False),
    Column("live_token", String(64), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("generation >= 0", name="ck_conversation_fence_generation"),
)

operation_outcome = Table(  # written in the same transaction as the effect
    "operation_outcome",
    metadata,
    Column("key", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("approval_id", String(36), ForeignKey("approval.id"), nullable=False),
    Column("card_digest", String(64), nullable=False),
    Column("status", String(12), nullable=False),
    Column("result_json", Text, nullable=False),
    Column("committed_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("status in ('committed','refused')", name="ck_operation_outcome_status"),
)

outbox = Table(
    "outbox",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("slot", String(40), nullable=False),
    Column("recipient", String(200), nullable=False),
    Column("subject", String(300), nullable=False),
    Column("body", Text, nullable=False),
    Column("status", String(12), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("delivered_at", DateTime(timezone=True), nullable=True),  # read only: delivery is never claimed now
    Column("detail", Text, nullable=True),
    # the approved message, as the owner approved it, and its one current attempt
    Column("message_id", String(300), nullable=True),
    Column("from_address", String(200), nullable=True),
    Column("from_name", String(200), nullable=True),
    Column("reply_to", String(200), nullable=True),
    Column("current_attempt_id", String(36), nullable=True),
    Column("next_try_at", DateTime(timezone=True), nullable=True),
    Column("tries", Integer, nullable=False, server_default="0"),
    Column("first_failed_at", DateTime(timezone=True), nullable=True),
    Column("accepted_at", DateTime(timezone=True), nullable=True),
    CheckConstraint("status in ('queued','sending','accepted','unknown','failed')", name="ck_outbox_status"),
    UniqueConstraint("company_id", "id", name="uq_outbox_company_id"),
)

outbox_attempt = Table(
    "outbox_attempt",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id", name="fk_outbox_attempt_company"),
           nullable=False),
    Column("outbox_id", String(36), ForeignKey("outbox.id"), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("lease_until", DateTime(timezone=True), nullable=False),
    Column("data_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("code", Integer, nullable=True),
    Column("result", String(16), nullable=True),
    Column("text", String(200), nullable=True),
    _company_fk(["outbox_id"], "outbox", "fk_outbox_attempt_outbox"),
    CheckConstraint("result is null or result in ('accepted','temporary','permanent','no_answer','lost_ownership',"
                    "'abandoned')", name="ck_outbox_attempt_result"),
)

file_object = Table(  # a stored file of a document: immutable, content-addressed (files.py)
    "file_object",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id", ondelete="RESTRICT"), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("size", BigInteger, nullable=False),
    Column("media_type", String(100), nullable=False),
    Column("voucher_type", String(40), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("retention_until", Date, nullable=True),  # NULL: kept as long as the books
    Column("render_inputs", Text, nullable=True),  # canonical JSON, the exact bytes
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_file_object_sha256"),
    CheckConstraint("size > 0 AND size <= 10485760", name="ck_file_object_size"),
    # the feedback file's JSON text only for the feedback voucher (files.FEEDBACK_TYPE, files.FEEDBACK_VOUCHER)
    CheckConstraint("media_type in ('application/pdf','image/png','image/jpeg') "
                    "OR (media_type = 'application/json' AND voucher_type = 'feedback')",
                    name="ck_file_object_media_type"),
    CheckConstraint("render_inputs IS NULL OR render_inputs::json IS NOT NULL", name="ck_file_object_render_inputs"),
    UniqueConstraint("company_id", "voucher_type", "voucher_id", "sha256", name="uq_file_object_document"),
    Index("ix_file_object_sha256", "sha256", "company_id"),
)

outbox_attachment = Table(
    "outbox_attachment",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id", name="fk_outbox_attachment_company"),
           nullable=False),
    Column("outbox_id", String(36), ForeignKey("outbox.id"), nullable=False),
    Column("name", String(200), nullable=False),
    Column("media_type", String(100), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("file_id", String(36), ForeignKey("file_object.id", ondelete="RESTRICT", name="fk_outbox_attachment_file"),
           nullable=False),  # a file a message names can never be removed
    _company_fk(["outbox_id"], "outbox", "fk_outbox_attachment_outbox"),
)

upload = Table(  # bytes from outside, held under the files root for 24 hours, outside the books (uploads.py)
    "upload",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id", ondelete="RESTRICT"), nullable=False),
    Column("person", String(100), nullable=False),  # the principal's name, as Ctx.actor carries it
    Column("name", String(200), nullable=False),  # the outbox name rule, checked in code
    Column("media_type", String(100), nullable=False),
    Column("size", BigInteger, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_upload_sha256"),
    CheckConstraint("size > 0 AND size <= 10485760", name="ck_upload_size"),
    CheckConstraint("media_type in ('application/pdf','image/png','image/jpeg','text/csv')",
                    name="ck_upload_media_type"),
    CheckConstraint("expires_at > created_at", name="ck_upload_expiry"),
    Index("ix_upload_person", "company_id", "person"),
    Index("ix_upload_expires", "expires_at"),
)

attachment = Table(  # a stored file kept with a document (attachments.py); removal hides it, the bytes stay
    "attachment",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id", ondelete="RESTRICT"), nullable=False),
    Column("file_id", String(36), ForeignKey("file_object.id", ondelete="RESTRICT"), nullable=False),
    Column("voucher_type", String(40), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("name", String(200), nullable=False),
    Column("copy_to_invoice", Boolean, nullable=False, default=False),
    Column("added_by", String(100), nullable=False),  # the principal's name
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("removed_at", DateTime(timezone=True), nullable=True),
    Column("removed_by", String(100), nullable=True),
    Column("operation_key", String(36), nullable=True),  # the attach card's key; one card attaches several files
    Column("removed_operation_key", String(36), nullable=True),  # the removal card's key; one card removes one file
    # no voucher check: every document a plugin declares may carry files, not three fixed sales types
    CheckConstraint("(removed_at is null) = (removed_by is null)", name="ck_attachment_removed_pair"),
    Index("ix_attachment_document", "company_id", "voucher_type", "voucher_id"),
    Index("ix_attachment_operation_key", "company_id", "operation_key"),
    Index("uq_attachment_removed_key", "company_id", "removed_operation_key", unique=True,
          postgresql_where=text("removed_operation_key IS NOT NULL")),
    Index("uq_attachment_document_file", "company_id", "voucher_type", "voucher_id", "file_id", unique=True,
          postgresql_where=text("removed_at IS NULL")),
)

plugin_install = Table(
    "plugin_install",
    metadata,
    Column("name", String(60), primary_key=True),
    Column("version", String(20), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("installed_at", DateTime(timezone=True), nullable=False),
    Column("manifest_digest", String(64), nullable=False),
    Column("artifact_digest", String(64), nullable=False),
    Column("after_core_revision", String(40), nullable=False),
    Column("status", String(12), nullable=False),
    # the one host the person named on the switch-on card of a connector that allows it; null for every other
    Column("person_host", String(253), nullable=True),
    CheckConstraint("status in ('installed','disabled')", name="ck_plugin_install_status"),
)

# One person's approval of one outside app's exact files in these books: the
# distribution, name and version approved, the manifest and files digests the
# approval binds, the signing statement's signature id (empty when the app
# carries no signature), who approved, when, and the card that approved it.
# Read before any outside import; never updated or deleted. A fresh approval
# for changed files under the same version appends beside the first, so the
# bound digests and signature are part of the key.
app_approval = Table(
    "app_approval",
    metadata,
    Column("distribution", String(120), nullable=False),
    Column("name", String(60), nullable=False),
    Column("version", String(40), nullable=False),
    Column("manifest_digest", String(64), nullable=False),
    Column("files_digest", String(64), nullable=False),
    Column("signature_id", String(64), nullable=False),
    Column("approver", String(100), nullable=False),
    Column("approved_at", DateTime(timezone=True), nullable=False),
    Column("card_key", String(36), nullable=False),
    PrimaryKeyConstraint("distribution", "name", "version", "manifest_digest", "files_digest",
                         "signature_id", name="pk_app_approval"),
    CheckConstraint("manifest_digest ~ '^[0-9a-f]{64}$'", name="ck_app_approval_manifest_digest"),
    CheckConstraint("files_digest ~ '^[0-9a-f]{64}$'", name="ck_app_approval_files_digest"),
    CheckConstraint("char_length(signature_id) in (0, 64)", name="ck_app_approval_signature_id"),
)

hosted_books_consent = Table(
    "hosted_books_consent",
    metadata,
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("profile_name", String(100), nullable=False),
    Column("provider", String(60), nullable=False),
    Column("model_id", String(200), nullable=False),
    Column("endpoint_host", String(253), nullable=False),
    Column("route_digest", String(64), nullable=False),
    Column("route_version", String(40), nullable=False),
    Column("retention_version", String(40), nullable=False),
    Column("wording_version", String(40), nullable=False),
    Column("consented_at", DateTime(timezone=True), nullable=False),
    Column("consented_by", String(100), nullable=False),
    Column("status", String(10), nullable=False),
    Column("approval_id", String(36), ForeignKey("approval.id", name="fk_hosted_consent_approval"),
           nullable=False),
    Column("operation_key", String(36), nullable=False),
    PrimaryKeyConstraint("company_id", "operation_key", name="pk_hosted_books_consent"),
    CheckConstraint("status in ('live','withdrawn')", name="ck_hosted_books_consent_status"),
    Index("uq_hosted_books_consent_live", "company_id", "profile_name", "provider", "model_id", "endpoint_host", unique=True, postgresql_where=text("status = 'live'")),
)

# The feedback switch of one company (feedback.py): written by the approved consent card in its own commit, flipped to
# withdrawn by the withdraw card, never deleted. At most one live record per company; none means feedback is off.
feedback_consent = Table(
    "feedback_consent",
    metadata,
    Column("id", String(36), primary_key=True),  # the consent card's operation key
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("wording_version", String(40), nullable=False),
    Column("status", String(10), nullable=False),
    Column("consented_at", DateTime(timezone=True), nullable=False),
    Column("consented_by", String(100), nullable=False),  # the approving person's name
    Column("approval_id", String(36), ForeignKey("approval.id", name="fk_feedback_consent_approval"), nullable=False),
    Column("withdrawn_at", DateTime(timezone=True), nullable=True),
    Column("withdrawn_by", String(100), nullable=True),
    Column("withdrawn_key", String(36), nullable=True),  # the withdraw card's operation key
    CheckConstraint("status in ('live','withdrawn')", name="ck_feedback_consent_status"),
    CheckConstraint("(status = 'withdrawn') = (withdrawn_at is not null AND withdrawn_by is not null "
                    "AND withdrawn_key is not null)", name="ck_feedback_consent_withdrawn"),
    Index("uq_feedback_consent_live", "company_id", unique=True, postgresql_where=text("status = 'live'")),
)

# One piece of feedback a person gave, with its date, under the consent live when it was saved. Kept after a withdraw.
feedback_answer = Table(
    "feedback_answer",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("consent_id", String(36), ForeignKey("feedback_consent.id", name="fk_feedback_answer_consent"),
           nullable=False),
    Column("answered_on", Date, nullable=False),  # the company's business date when it was saved
    Column("answer", Text, nullable=False),  # the person's own words, as given
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_feedback_answer_consent", "company_id", "consent_id"),
)

# The owner's answer about the earlier books: did they count money on the day it came in or went out (basis "cash"),
# or not ("accrual")? An answer names the income and cost accounts that the old invoices and old bills count on, and
# optionally the cost account of old wages. Inserted only: the newest answer (the highest `seq`) counts, the older
# rows stay as the record. "I do not know" is no row.
earlier_books = Table(
    "earlier_books",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("seq", Integer, nullable=False),  # the answer's place in the company's order, from 1
    Column("basis", String(10), nullable=False),
    Column("income_account_id", String(36), nullable=True),
    Column("cost_account_id", String(36), nullable=True),
    Column("wage_account_id", String(36), nullable=True),
    Column("answered_by", String(100), nullable=False),
    Column("answered_on", Date, nullable=False),  # the company's business date when it was given
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("card_key", String(36), nullable=False),  # the operation key of the card that gave it
    _company_fk(["income_account_id"], "account", "fk_earlier_books_income"),
    _company_fk(["cost_account_id"], "account", "fk_earlier_books_cost"),
    _company_fk(["wage_account_id"], "account", "fk_earlier_books_wage"),
    UniqueConstraint("company_id", "id", name="uq_earlier_books_company_id"),
    UniqueConstraint("company_id", "seq", name="uq_earlier_books_seq"),
    CheckConstraint("basis in ('cash','accrual')", name="ck_earlier_books_basis"),
    CheckConstraint("seq > 0", name="ck_earlier_books_seq"),
    # a cash answer names both accounts; an accrual answer names none
    CheckConstraint("(basis = 'cash' and income_account_id is not null and cost_account_id is not null) "
                    "or (basis = 'accrual' and income_account_id is null and cost_account_id is null "
                    "and wage_account_id is null)", name="ck_earlier_books_accounts"),
)

# What an answer says about one old item: the sales tax inside it, and whether it is left out (an old bill for goods
# or machines). Only an item with a tax or left out has a row. The item is an id of the sales app, of the
# purchases side or of core's old balances, so it has no foreign key.
earlier_books_item = Table(
    "earlier_books_item",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("answer_id", String(36), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("tax", MoneyText, nullable=False),
    Column("left_out", Boolean, nullable=False),
    _company_fk(["answer_id"], "earlier_books", "fk_earlier_books_item_answer"),
    UniqueConstraint("company_id", "answer_id", "kind", "item_id", name="uq_earlier_books_item"),
    CheckConstraint("kind in ('invoice','customer_balance','bill','supplier_balance')",
                    name="ck_earlier_books_item_kind"),
    CheckConstraint(scale_check("tax", "currency"), name="ck_earlier_books_item_tax_scale"),
    CheckConstraint(sign_check("tax", "not_negative"), name="ck_earlier_books_item_tax_sign"),
    CheckConstraint("tax::numeric > 0 or left_out", name="ck_earlier_books_item_says_something"),
    CheckConstraint("not left_out or kind in ('bill','supplier_balance')", name="ck_earlier_books_item_left_out"),
)

# Core's tables, a fixed set: the loader checks marks against it, so neither a
# table registered early nor a changed mark can make a table core's or take
# one away (plugin interface: ownership is a mark, not import order).
CORE_TABLES = frozenset({"currency", "company", "fiscal_year", "fiscal_period", "account", "account_role",
                         "party", "item", "uom",
                         "posting_chain_head", "posting", "ledger_entry", "dimension_set", "dimension_type",
                         "dimension_value", "number_series", "audit_log", "approval", "policy_limit",
                         "principal", "principal_grant", "principal_sign_in", "principal_session",
                         "hosted_books_consent", "feedback_consent", "feedback_answer",
                         "operation_outcome", "conversation_fence", "outbox",
                         "outbox_attempt", "outbox_attachment", "file_object", "upload", "attachment",
                         "plugin_install", "app_approval", "earlier_books", "earlier_books_item", "erpclaw_books",
                         "books_identity", "fiscal_year_close",
                         "system_of_record", "external_ref", "account_map", "sync_payload", "sync_journal"})
from .payable_tables import PAYABLE_TABLES  # noqa: E402  (core's supplier payables tables)
from .receivable_tables import customer_opening_receivable

CORE_TABLES = CORE_TABLES | PAYABLE_TABLES | frozenset({"customer_opening_receivable"})
for _name in CORE_TABLES:
    metadata.tables[_name].info["owner"] = "core"

# The PostgreSQL runtime role's privileges on each core table.
# UPDATE names only the columns the engine sets; DELETE only where it
# deletes; a SELECT ... FOR UPDATE needs an UPDATE privilege on its table, so the
# locked tables are among them. tests/test_runtime_role.py derives each from the code.
RUNTIME = {
    "currency": READ, "erpclaw_books": READ, "books_identity": READ,
    "hosted_books_consent": READ,
    # the consent card inserts the record; the withdraw card sets these four; a capture and a withdraw lock the record
    # through their read set
    "feedback_consent": Runtime(insert=True, update=("status", "withdrawn_at", "withdrawn_by", "withdrawn_key")),
    "feedback_answer": APPEND,  # the capture card inserts one answer; never updated or deleted
    # the setup card sets a pending company's choices; a trigger refuses the runtime role's change once it is ready
    "company": Runtime(insert=True, update=("name", "functional_currency", "fiscal_year_start_month", "date_order",
                                            "status", "time_zone", "address_line1", "address_line2", "city",
                                            "postcode", "country", "email", "phone", "tax_number",
                                            "logo_sha256", "logo_media_type")),
    # change_account sets an account's role, name, number, parent and archive flag (frozen); merge_accounts
    # sets the source frozen and points it at its target
    "account": Runtime(insert=True, update=("account_type", "name", "number", "parent_id", "frozen",
                                            "merged_into_id")),
    "party": Runtime(insert=True, update=("name", "email", "city", "city_key", "code", "phone", "tax_number",
                                          "currency", "payment_days", "on_hold", "hold_until")),
    "item": Runtime(insert=True, update=("kind", "name", "unit", "purchase_unit", "sales_unit", "code", "status",
                                         "replaced_by", "lot_tracked", "lot_required_on", "serial_tracked",
                                         "shelf_life_days", "min_shelf_life_days")),
    "posting": APPEND, "ledger_entry": APPEND, "dimension_set": APPEND, "dimension_type": Runtime(insert=True),
    "dimension_value": Runtime(insert=True, update=("frozen",)),
    # The role registry is read by cards and written by the owner-side loader; units are added by a card
    # and never updated or deleted (a used unit's factor is locked). The item, party, company and payable
    # UPDATE marks widen when a card needs them; grants apply from this dict, no migration.
    "account_role": READ, "uom": APPEND,
    "fiscal_year_close": APPEND, "audit_log": APPEND,
    "external_ref": APPEND, "account_map": APPEND, "sync_payload": APPEND, "sync_journal": APPEND,
    "posting_chain_head": Runtime(insert=True, update=("last_seq", "last_hash")),
    "fiscal_year": Runtime(insert=True, update=("status",)),
    "fiscal_period": Runtime(insert=True, update=("status",)),
    "number_series": Runtime(insert=True, update=("next_value",)),
    "approval": Runtime(insert=True, update=("status", "decided_at", "approved_by", "approver_grants_version",
                                             "decision_json")),
    "conversation_fence": Runtime(insert=True, update=("generation", "live_token", "updated_at")),
    "operation_outcome": APPEND,
    # the owner's limit card inserts the company's row, or sets its limit, who set it, when and by which card; the
    # row is locked as the card's read set at approval
    "policy_limit": Runtime(insert=True, update=("routine_limit", "set_by", "set_at", "operation_key")),
    # inserted by the add_person card and locked FOR SHARE at commit; the change_person and remove_person cards
    # (people.py) set a person's disabled flag and grants version, and delete grant rows; never a person's
    # other columns, and never a DELETE of a person
    "principal": Runtime(insert=True, update=("disabled", "grants_version")),
    "principal_grant": Runtime(insert=True, delete=True),
    "principal_sign_in": Runtime(update=("used_at",)),
    "principal_session": Runtime(insert=True, update=("last_seen_at", "idle_expires_at", "ended_at", "ended_why")),
    "outbox": Runtime(insert=True, update=("status", "detail", "current_attempt_id", "next_try_at", "tries",
                                           "first_failed_at", "accepted_at")),
    "outbox_attempt": Runtime(insert=True, update=("data_at", "finished_at", "code", "result", "text")),
    "outbox_attachment": APPEND,
    "file_object": APPEND,  # removed only by the retention job, as the owner
    # an upload is held, then consumed by an attach card or pruned after 24 hours; never updated
    "upload": Runtime(insert=True, delete=True),
    # an attachment is added by an attach card and hidden by a remove card; never deleted
    "attachment": Runtime(insert=True, update=("removed_at", "removed_by", "removed_operation_key")),
    # installing is an owner command; the switch-on card sets the status and the person's host
    "plugin_install": Runtime(update=("status", "person_host"), delete=True),
    # an approval is inserted by its card and never changed or removed
    "app_approval": APPEND,
    # an answer about the earlier books and what it says of each item are inserted by one card, never changed
    "earlier_books": APPEND, "earlier_books_item": APPEND,
    "system_of_record": Runtime(insert=True, delete=True),
}
for _name, _policy in RUNTIME.items():
    metadata.tables[_name].info["runtime"] = _policy
