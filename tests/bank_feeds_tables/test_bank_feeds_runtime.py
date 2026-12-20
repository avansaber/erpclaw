"""The runtime login appends to the feed tables and changes only the columns each policy names: the connection's
state and fetch columns, the account map's name, currency and bank account, the staged line's state and statement
name. Every other column and DELETE on all three tables are refused."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

import erpclaw_bank_feeds.tables as t
from erpclaw_core.db import Runtime, make_engine, metadata
from erpclaw_core.grants import apply_grants, privilege_differences

from feeds_support import NOW, account_id, company_ids, run_branch

UPDATES = {
    "feed_connection": ("state", "fetch_day", "fetches", "last_fetch_at", "newest_posted"),
    "feed_account_map": ("name", "currency", "bank_account_id"),
    "feed_staged_line": ("state", "statement_name"),
}
ROWS = {"feed_connection": "conn-1", "feed_account_map": "map-1", "feed_staged_line": "staged-1"}


def test_runtime_policies_name_exactly_the_columns_the_runtime_changes():
    assert metadata.tables["feed_connection"].info["runtime"] == Runtime(insert=True,
                                                                         update=UPDATES["feed_connection"])
    assert metadata.tables["feed_account_map"].info["runtime"] == Runtime(insert=True,
                                                                          update=UPDATES["feed_account_map"])
    assert metadata.tables["feed_staged_line"].info["runtime"] == Runtime(insert=True,
                                                                          update=UPDATES["feed_staged_line"])
    for name in UPDATES:
        policy = metadata.tables[name].info["runtime"]
        assert policy.insert and not policy.delete and not policy.lock, name


@pytest.fixture
def runtime_books(engine, runtime_login):
    """The branch at its head with one connection, one bound account and one staged line, written by the runtime
    login after the grants are applied."""
    role = make_url(runtime_login).username
    with engine.begin() as conn:
        run_branch(conn)
        company = company_ids(conn)[0]
        bound = account_id(conn, company)
        apply_grants(conn, role)
        assert privilege_differences(conn, role) == []
    rt = make_engine(runtime_login)
    with rt.begin() as conn:
        conn.execute(t.connection.insert().values(id="conn-1", company_id=company, label="Main"))
        conn.execute(t.account_map.insert().values(
            id="map-1", company_id=company, connection_id="conn-1", provider_account_id="acct-1",
            name="Everyday", currency="USD", bank_account_id=bound))
        conn.execute(t.staged_line.insert().values(
            id="staged-1", company_id=company, connection_id="conn-1", provider_account_id="acct-1",
            provider_line_id="line-1", line_date=date(2026, 10, 20), currency="USD",
            amount=Decimal("10.50"), description="Groceries", fetched_at=NOW))
    try:
        yield rt, company, bound
    finally:
        rt.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_runtime_login_changes_each_granted_column(runtime_books):
    rt, company, bound = runtime_books
    later = datetime(2026, 10, 27, 9, 30, tzinfo=timezone.utc)
    with rt.begin() as conn:
        t.set_connection_state(conn, company, "conn-1", "disabled")
        t.set_connection_fetch(conn, company, "conn-1", date(2026, 10, 27), 2, later, date(2026, 10, 25))
        t.set_account_details(conn, company, "map-1", "Everyday Checking", "EUR")
        t.set_account_bank(conn, company, "map-1", None)
    with rt.connect() as conn:
        got = conn.execute(select(*(t.connection.c[c] for c in UPDATES["feed_connection"]))).one()
        mapped = conn.execute(select(*(t.account_map.c[c] for c in UPDATES["feed_account_map"]))).one()
    assert tuple(got) == ("disabled", date(2026, 10, 27), 2, later, date(2026, 10, 25))
    assert tuple(mapped) == ("Everyday Checking", "EUR", None)
    with rt.begin() as conn:
        t.set_account_bank(conn, company, "map-1", bound)
        t.set_connection_state(conn, company, "conn-1", "active")
    with rt.connect() as conn:
        assert conn.execute(select(t.account_map.c.bank_account_id)).scalar_one() == bound
        assert conn.execute(select(t.connection.c.state)).scalar_one() == "active"


@pytest.mark.parametrize("name", sorted(UPDATES))
@pytest.mark.postgres_only("roles and grants")
def test_runtime_login_changes_no_other_column_and_deletes_nothing(runtime_books, name):
    rt, _, _ = runtime_books
    table = metadata.tables[name]
    others = [c for c in table.c if c.name not in UPDATES[name]]
    assert others
    for column in others:  # each column set to itself: only the privilege can refuse it
        with pytest.raises(DBAPIError, match="permission denied"):
            with rt.begin() as conn:
                conn.execute(table.update().where(table.c.id == ROWS[name]).values({column.name: column}))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(table.delete().where(table.c.id == ROWS[name]))
