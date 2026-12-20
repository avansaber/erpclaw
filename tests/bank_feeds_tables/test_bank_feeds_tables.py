"""The feed tables' keys and checks, on books with the branch run."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

import erpclaw_bank_feeds.tables as t
from feeds_support import NOW, account_id, add_company, company_ids, run_branch


@pytest.fixture
def fed(engine):
    with engine.begin() as conn:
        run_branch(conn)
    return engine


def _tables():
    return t


def _company(fed) -> str:
    with fed.connect() as conn:
        return company_ids(conn)[0]


def _connect(conn, t, ident, company, label="Main"):
    conn.execute(t.connection.insert().values(id=ident, company_id=company, label=label))


def test_one_connection_for_each_set_of_books(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company, "Main")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="(?:uq_feed_connection_company|UNIQUE constraint failed)"):
            _connect(conn, t, "conn-2", company, "Other")


@pytest.mark.postgres_only("more than one company in one books file")
def test_labels_are_unique_in_one_set_of_books(fed):
    t = _tables()
    first = _company(fed)
    with fed.begin() as conn:
        add_company(conn, "company-second")
        _connect(conn, t, "conn-1", first, "Main")
        _connect(conn, t, "conn-2", "company-second", "Main")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="uq_feed_connection"):
            _connect(conn, t, "conn-3", "company-second", "Main")


def test_connection_state_and_budget_checks(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company)
    for state in ("active", "disabled"):
        with fed.begin() as conn:
            conn.execute(t.connection.update().where(t.connection.c.id == "conn-1").values(state=state))
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="ck_feed_connection_state"):
            conn.execute(t.connection.update().where(t.connection.c.id == "conn-1").values(state="zzz"))
    for fetches in (0, 4):
        with fed.begin() as conn:
            conn.execute(t.connection.update().where(t.connection.c.id == "conn-1").values(fetches=fetches))
    for fetches in (-1, 5):
        with fed.begin() as conn:
            with pytest.raises(IntegrityError, match="ck_feed_connection_fetches"):
                conn.execute(t.connection.update().where(t.connection.c.id == "conn-1").values(fetches=fetches))


def test_connection_server_defaults(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company)
    with fed.connect() as conn:
        row = conn.execute(select(t.connection).where(t.connection.c.id == "conn-1")).mappings().one()
    assert (row["state"], row["fetches"]) == ("active", 0)
    assert (row["fetch_day"], row["last_fetch_at"], row["newest_posted"]) == (None, None, None)


def _map(conn, t, ident, company, connection, provider="acct-1", account=None):
    conn.execute(t.account_map.insert().values(
        id=ident, company_id=company, connection_id=connection, provider_account_id=provider,
        name="Everyday", currency="USD", bank_account_id=account))


def _line(conn, t, ident, company, connection, provider="acct-1", line="line-1", amount=Decimal("10.50"),
          currency="USD", state=None):
    values = dict(id=ident, company_id=company, connection_id=connection, provider_account_id=provider,
                  provider_line_id=line, line_date=date(2026, 10, 20), currency=currency, amount=amount,
                  description="Groceries", fetched_at=NOW)
    if state is not None:
        values["state"] = state
    conn.execute(t.staged_line.insert().values(**values))


def test_second_staged_row_of_one_provider_line_refuses(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company)
        _line(conn, t, "staged-1", company, "conn-1")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="(?:uq_feed_staged_line_provider_line|UNIQUE constraint failed)"):
            _line(conn, t, "staged-2", company, "conn-1")
    with fed.begin() as conn:
        _line(conn, t, "staged-3", company, "conn-1", provider="acct-2")


def test_staged_state_check(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company)
        _line(conn, t, "staged-1", company, "conn-1")
        _line(conn, t, "staged-2", company, "conn-1", line="line-2", state="imported")
        _line(conn, t, "staged-3", company, "conn-1", line="line-3", state="skipped")
    with fed.connect() as conn:
        states = conn.execute(select(t.staged_line.c.state).order_by(t.staged_line.c.id)).scalars().all()
    assert states == ["staged", "imported", "skipped"]
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="ck_feed_staged_line_state"):
            _line(conn, t, "staged-4", company, "conn-1", line="line-4", state="zzz")


@pytest.mark.postgres_only("roles and grants")
def test_staged_amount_scale_and_sign(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company)
        _line(conn, t, "staged-1", company, "conn-1", amount=Decimal("-3.25"))
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="ck_feed_staged_line_amount_scale"):
            _line(conn, t, "staged-2", company, "conn-1", line="line-2", amount=Decimal("10.5"))
    with fed.begin() as conn:
        _line(conn, t, "staged-3", company, "conn-1", line="line-3", amount=Decimal("10"), currency="JPY")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="ck_feed_staged_line_amount_scale"):
            _line(conn, t, "staged-4", company, "conn-1", line="line-4", amount=Decimal("10.5"),
                  currency="JPY")


def test_account_map_keys_and_binding(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        _connect(conn, t, "conn-1", company)
        _map(conn, t, "map-1", company, "conn-1")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="(?:uq_feed_account_map_provider_account|UNIQUE constraint failed)"):
            _map(conn, t, "map-2", company, "conn-1")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="(?:fk_feed_account_map_connection|FOREIGN KEY constraint failed)"):
            _map(conn, t, "map-3", company, "conn-missing", provider="acct-2")
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="(?:fk_feed_account_map_account|FOREIGN KEY constraint failed)"):
            _map(conn, t, "map-4", company, "conn-1", provider="acct-3", account="account-missing")
    with fed.begin() as conn:
        bound = account_id(conn, company)
        conn.execute(t.account_map.update().where(t.account_map.c.id == "map-1").values(
            name="Renamed", currency="EUR", bank_account_id=bound))
    with fed.connect() as conn:
        row = conn.execute(select(t.account_map).where(t.account_map.c.id == "map-1")).mappings().one()
    assert (row["name"], row["currency"], row["bank_account_id"]) == ("Renamed", "EUR", bound)


def test_staged_line_names_its_connection(fed):
    t = _tables()
    company = _company(fed)
    with fed.begin() as conn:
        with pytest.raises(IntegrityError, match="(?:fk_feed_staged_line_connection|FOREIGN KEY constraint failed)"):
            _line(conn, t, "staged-1", company, "conn-missing")
