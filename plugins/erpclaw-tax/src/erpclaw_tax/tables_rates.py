"""Tables owned by the tax plugin for rates (tax_0001): one dated row per tax
version, and one row per customer's exemption.

A tax keeps every dated version of its rate: `change_tax_rate` closes the
latest version and inserts a new one, so posted lines keep their meaning.
Each tax gets its own liability account under Liabilities (2000); versions
of one tax share it. Amounts here are plain text, never the ledger's money
types: storing a rate moves no money.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, ForeignKeyConstraint, Index, String, Table, Text,
                        UniqueConstraint, text)

from erpclaw_core.db import Runtime, metadata

RATE_SHAPE = "rate ~ '^(0|[1-9][0-9]*)(\\.[0-9]{1,3})?$' AND rate::numeric BETWEEN 0 AND 100"
FIXED_SHAPE = "fixed_amount ~ '^(0|[1-9][0-9]*)(\\.[0-9]+)?$'"

tax_rate = Table(
    "tax_rate", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("name", String(60), nullable=False),
    Column("kind", String(8), nullable=False),
    Column("type", String(8), nullable=False),
    Column("rate", Text, nullable=True),  # percent text, up to 3 places, null unless percent
    Column("fixed_amount", Text, nullable=True),  # money text, null unless fixed
    Column("price_included", Boolean, nullable=False),
    Column("start_date", Date, nullable=True),
    Column("end_date", Date, nullable=True),
    Column("active", Boolean, nullable=False),
    Column("liability_account_id", String(36), nullable=False),
    Column("source", Text, nullable=True),  # where the rate was checked, null when unchecked
    Column("checked_on", Date, nullable=True),
    ForeignKeyConstraint(["company_id"], ["company.id"], name="fk_tax_rate_company"),
    ForeignKeyConstraint(["company_id", "liability_account_id"], ["account.company_id", "account.id"],
                         name="fk_tax_rate_liability_account"),
    UniqueConstraint("company_id", "id", name="uq_tax_rate_company_id"),
    UniqueConstraint("company_id", "name", "start_date", name="uq_tax_rate_version"),
    CheckConstraint("char_length(name) BETWEEN 1 AND 60", name="ck_tax_rate_name"),
    CheckConstraint("kind in ('sale','purchase','both')", name="ck_tax_rate_kind"),
    CheckConstraint("type in ('percent','fixed')", name="ck_tax_rate_type"),
    CheckConstraint("(type = 'percent') = (rate IS NOT NULL)", name="ck_tax_rate_percent_value"),
    CheckConstraint("(type = 'fixed') = (fixed_amount IS NOT NULL)", name="ck_tax_rate_fixed_value"),
    CheckConstraint(f"rate IS NULL OR ({RATE_SHAPE})", name="ck_tax_rate_rate"),
    CheckConstraint(f"fixed_amount IS NULL OR ({FIXED_SHAPE})", name="ck_tax_rate_fixed"),
    CheckConstraint("end_date IS NULL OR start_date IS NULL OR end_date >= start_date",
                    name="ck_tax_rate_dates"),
)

tax_exempt_party = Table(
    "tax_exempt_party", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("exempt", Boolean, nullable=False),
    ForeignKeyConstraint(["company_id"], ["company.id"], name="fk_tax_exempt_party_company"),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_tax_exempt_party_customer"),
    UniqueConstraint("company_id", "id", name="uq_tax_exempt_party_company_id"),
    UniqueConstraint("company_id", "customer_id", name="uq_tax_exempt_party_customer"),
)

# The tax an item holds for sales (tax_0007): one row for each company, item and side. A row with no item is the
# normal tax of the books. `taxes` is a JSON list of pairs [held tax id, id of its other form or ""]; the empty
# list means "no tax". A row is removed to clear it. An empty item is not equal to another empty one in a unique
# key, so the row of the books has its own partial unique index.
tax_item = Table(
    "tax_item", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=True),
    Column("side", String(8), nullable=False),
    Column("taxes", Text, nullable=False),
    Column("set_on", Date, nullable=False),
    ForeignKeyConstraint(["company_id"], ["company.id"], name="fk_tax_item_company"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_tax_item_item"),
    UniqueConstraint("company_id", "id", name="uq_tax_item_company_id"),
    UniqueConstraint("company_id", "item_id", "side", name="uq_tax_item_item_side"),
    CheckConstraint("side in ('sale','purchase')", name="ck_tax_item_side"),
    Index("uq_tax_item_books_side", "company_id", "side", unique=True, postgresql_where=text("item_id IS NULL")),
)

# Ownership is a mark on each table (plugin interface: not inferred from import order).
tax_rate.info["owner"] = "tax"
# a change writes only these: renames, closing a version, switching off or on
tax_rate.info["runtime"] = Runtime(insert=True, update=("name", "end_date", "active"))
tax_exempt_party.info["owner"] = "tax"
tax_exempt_party.info["runtime"] = Runtime(insert=True, update=("exempt",))
tax_item.info["owner"] = "tax"
# a held tax changes by its list and its day; clearing it removes the row
tax_item.info["runtime"] = Runtime(insert=True, update=("taxes", "set_on"), delete=True)
