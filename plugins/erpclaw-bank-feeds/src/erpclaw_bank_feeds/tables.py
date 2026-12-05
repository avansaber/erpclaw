"""Tables owned by the bank feeds plugin (prefix feed_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`. One connection per set of books: the provider's access
address lives in the key store, never here, so the row holds only the label,
the state and the fetch budget. One map row per provider account, unbound
until the bind card names the bank account. Staged lines stay outside the
books until the import card moves them into bank statements; pending lines
are never stored. Staged money is signed (money in positive, money out
negative), so its column carries the currency's scale check and no sign check.
"""
from sqlalchemy import (CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String,
                        Table, UniqueConstraint)

from erpclaw_core.db import MoneyText, Runtime, metadata, scale_check

from . import tables as _self  # the tables through the module, for the update helpers below

CONNECTION_STATES = "state in ('active','disabled')"
STAGED_STATES = "state in ('staged','imported','skipped')"


def _signed(table: str, column: str) -> CheckConstraint:
    """A signed money column's only check: the currency's exact scale."""
    return CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale")


connection = Table(
    "feed_connection", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("label", String(60), nullable=False),
    Column("state", String(8), nullable=False, server_default="active"),
    Column("fetch_day", Date, nullable=True),
    Column("fetches", Integer, nullable=False, server_default="0"),
    Column("last_fetch_at", DateTime(timezone=True), nullable=True),
    Column("newest_posted", Date, nullable=True),
    UniqueConstraint("company_id", "id", name="uq_feed_connection_company_id"),
    UniqueConstraint("company_id", name="uq_feed_connection_company"),
    UniqueConstraint("company_id", "label", name="uq_feed_connection_label"),
    CheckConstraint(CONNECTION_STATES, name="ck_feed_connection_state"),
    CheckConstraint("fetches between 0 and 4", name="ck_feed_connection_fetches"),
)

connection.info["owner"] = "bank_feeds"
connection.info["runtime"] = Runtime(insert=True, update=("state", "fetch_day", "fetches", "last_fetch_at",
                                                         "newest_posted"))

account_map = Table(
    "feed_account_map", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("connection_id", String(36), nullable=False),
    Column("provider_account_id", String(200), nullable=False),
    Column("name", String(200), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("bank_account_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "connection_id"],
                         ["feed_connection.company_id", "feed_connection.id"],
                         name="fk_feed_account_map_connection"),
    ForeignKeyConstraint(["company_id", "bank_account_id"], ["account.company_id", "account.id"],
                         name="fk_feed_account_map_account"),
    UniqueConstraint("company_id", "id", name="uq_feed_account_map_company_id"),
    UniqueConstraint("connection_id", "provider_account_id", name="uq_feed_account_map_provider_account"),
)

account_map.info["owner"] = "bank_feeds"
account_map.info["runtime"] = Runtime(insert=True, update=("name", "currency", "bank_account_id"))

staged_line = Table(
    "feed_staged_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("connection_id", String(36), nullable=False),
    Column("provider_account_id", String(200), nullable=False),
    Column("provider_line_id", String(200), nullable=False),
    Column("line_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("description", String(500), nullable=False),
    Column("state", String(8), nullable=False, server_default="staged"),
    Column("statement_name", String(200), nullable=True),
    Column("fetched_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "connection_id"],
                         ["feed_connection.company_id", "feed_connection.id"],
                         name="fk_feed_staged_line_connection"),
    UniqueConstraint("company_id", "id", name="uq_feed_staged_line_company_id"),
    UniqueConstraint("connection_id", "provider_account_id", "provider_line_id",
                     name="uq_feed_staged_line_provider_line"),
    CheckConstraint(STAGED_STATES, name="ck_feed_staged_line_state"),
    _signed("feed_staged_line", "amount"),
)

staged_line.info["owner"] = "bank_feeds"
staged_line.info["runtime"] = Runtime(insert=True, update=("state", "statement_name"))


def set_connection_state(conn, company_id, row_id, state):
    """The connection switched on or off, as the runtime may change it."""
    c = _self.connection.c
    conn.execute(_self.connection.update().where(c.company_id == company_id, c.id == row_id).values(state=state))


def set_connection_fetch(conn, company_id, row_id, fetch_day, fetches, last_fetch_at, newest_posted):
    """The day's fetch count and the newest final line seen, as the runtime may change them."""
    c = _self.connection.c
    conn.execute(_self.connection.update().where(c.company_id == company_id, c.id == row_id).values(
        fetch_day=fetch_day, fetches=fetches, last_fetch_at=last_fetch_at, newest_posted=newest_posted))


def set_account_details(conn, company_id, row_id, name, currency):
    """The provider account's name and currency as the provider last gave them."""
    c = _self.account_map.c
    conn.execute(_self.account_map.update().where(c.company_id == company_id, c.id == row_id).values(
        name=name, currency=currency))


def set_account_bank(conn, company_id, row_id, bank_account_id):
    """The bank account a provider account is bound to, or none."""
    c = _self.account_map.c
    conn.execute(_self.account_map.update().where(c.company_id == company_id, c.id == row_id).values(
        bank_account_id=bank_account_id))


def set_staged_line_state(conn, company_id, row_id, state, statement_name):
    """A staged line leaves the staged state: imported into the named statement, or skipped (no statement).
    Only a line still staged changes; returns the count of lines changed, 0 when it had already left."""
    c = _self.staged_line.c
    done = conn.execute(_self.staged_line.update().where(
        c.company_id == company_id, c.id == row_id, c.state == "staged").values(
        state=state, statement_name=statement_name))
    return done.rowcount
