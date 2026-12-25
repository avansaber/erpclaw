"""Till configuration, cash counts and immutable counter receipts."""
from sqlalchemy import (Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
                        String, Table, Text, UniqueConstraint, text)

from erpclaw_core.db import APPEND, Runtime, metadata


def identity():
    return (Column("id", String(36), primary_key=True),
            Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
            UniqueConstraint("company_id", "id"))


def reference(field, table):
    return ForeignKeyConstraint(["company_id", field], [f"{table}.company_id", f"{table}.id"])


ACCOUNTS = ("cash_account", "card_account", "rounding_gain_account", "rounding_loss_account", "over_short_account")
TILL_FIELDS = ("warehouse_id", "warehouse_name", "customer_id", "default_taxes", "cash_step", *ACCOUNTS)

till = Table(
    "pos_till", metadata, *identity(),
    Column("name", String(140), nullable=False), Column("name_key", Text, nullable=False),
    Column("warehouse_id", String(36), nullable=False), Column("warehouse_name", String(140), nullable=False),
    Column("customer_id", String(36), nullable=False), reference("customer_id", "party"),
    Column("default_taxes", Text, nullable=False), Column("cash_step", String(12)),
    *(Column(key, String(36), nullable=key not in ("cash_account", "over_short_account")) for key in ACCOUNTS),
    *(reference(key, "account") for key in ACCOUNTS),
    UniqueConstraint("company_id", "name_key"),
    info={"owner": "pos", "runtime": Runtime(insert=True, update=TILL_FIELDS)},
)

session = Table(
    "pos_session", metadata, *identity(), Column("number", String(40), nullable=False),
    Column("till_id", String(36), nullable=False), reference("till_id", "pos_till"),
    Column("opened_at", DateTime(timezone=True), nullable=False), Column("opened_by", Text, nullable=False),
    Column("float_counted", String(40), nullable=False), Column("closed_at", DateTime(timezone=True)),
    Column("closed_by", Text), Column("close_figures", Text),
    UniqueConstraint("company_id", "number"),
    Index("uq_pos_open_till", "company_id", "till_id", unique=True, postgresql_where=text("closed_at IS NULL")),
    info={"owner": "pos", "runtime": Runtime(insert=True, update=("closed_at", "closed_by", "close_figures"))},
)

sale = Table(
    "pos_sale", metadata, *identity(), Column("number", String(40), nullable=False),
    Column("session_id", String(36), nullable=False), reference("session_id", "pos_session"),
    Column("date", Date, nullable=False), Column("sold_at", DateTime(timezone=True), nullable=False),
    Column("invoice_id", String(36), nullable=False), Column("invoice", String(40), nullable=False),
    Column("customer_id", String(36), nullable=False), reference("customer_id", "party"),
    Column("operation_key", String(64), nullable=False), Column("lines", Text, nullable=False),
    Column("invoice_rows", Text, nullable=False), Column("figures", Text, nullable=False),
    UniqueConstraint("company_id", "number"), UniqueConstraint("company_id", "invoice_id"),
    UniqueConstraint("company_id", "operation_key"), info={"owner": "pos", "runtime": APPEND},
)

tender = Table(
    "pos_sale_tender", metadata, *identity(), Column("sale_id", String(36), nullable=False),
    reference("sale_id", "pos_sale"), Column("position", Integer, nullable=False),
    Column("kind", String(8), nullable=False), Column("amount", String(40), nullable=False),
    Column("account_id", String(36), nullable=False), reference("account_id", "account"),
    Column("account", Text, nullable=False), Column("payment_id", String(36), nullable=False),
    Column("payment", String(40), nullable=False), UniqueConstraint("company_id", "sale_id", "position"),
    Column("standing_payment", String(40)),
    UniqueConstraint("company_id", "payment_id"),
    info={"owner": "pos", "runtime": Runtime(insert=True)},
)
sale_return = Table(
    "pos_sale_return", metadata, *identity(),
    Column("sale_id", String(36), nullable=False), reference("sale_id", "pos_sale"),
    Column("tender_id", String(36), nullable=False), reference("tender_id", "pos_sale_tender"),
    Column("number", String(60), nullable=False), Column("operation_key", String(64), nullable=False),
    Column("returned_at", DateTime(timezone=True), nullable=False),
    Column("details", Text, nullable=False),
    # The session whose drawer or card count carries the return. Empty = the session of the sale.
    Column("session_id", String(36)), reference("session_id", "pos_session"),
    UniqueConstraint("company_id", "number"), UniqueConstraint("company_id", "operation_key"),
    info={"owner": "pos", "runtime": APPEND},
)
TABLES = [till, session, sale, tender, sale_return]
