"""The runtime login on the new grants: it inserts a rule, changes a
statement's status, and the database refuses the rest: a rule's conditions,
target and active flag change; its name, priority and company never; no
delete.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_bank import tables as t
from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_core.db import make_engine

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _ids(engine):
    with engine.connect() as conn:
        company = conn.execute(select(m.company.c.id).where(
            m.company.c.name == "Stark Manufacturing")).scalar_one()
        leaf = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company, m.account.c.number == "1100")).scalar_one()
    return company, leaf


def _statement(engine, company: str, leaf: str) -> str:
    sid = new_id()
    with engine.begin() as conn:
        conn.execute(t.statement.insert().values(
            id=sid, company_id=company, account_id=leaf, name="feed-1100-1", format="feed",
            currency="USD", statement_date=date(2026, 11, 29), start_balance=None,
            end_balance=None, total_amount=Decimal("8.00"), line_count=1,
            file_sha256="5" * 64, status="draft", operation_key=None, created_at=NOW))
    return sid


def test_the_runtime_login_inserts_a_rule_and_reads_its_defaults(engine, rt):
    company, _leaf = _ids(engine)
    rid = new_id()
    with rt.begin() as conn:
        conn.execute(t.rule.insert().values(
            id=rid, company_id=company, name="Office", priority=1,
            entry_kind="expense", created_at=NOW))
    with rt.connect() as conn:
        stored = conn.execute(select(t.rule).where(t.rule.c.id == rid)).mappings().one()
        assert (stored["active"], stored["text_match"], stored["direction"], stored["memo"]) == \
            (True, "contains", "any", "")


@pytest.mark.parametrize("column,value", [("name", "'Renamed'"), ("priority", "9"),
                                          ("company_id", "'00000000-0000-0000-0000-000000000000'"),
                                          ("id", "'00000000-0000-0000-0000-000000000001'")])
@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_changes_no_fixed_rule_column(engine, rt, column, value):
    company, _leaf = _ids(engine)
    rid = new_id()
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(
            id=rid, company_id=company, name="Office", priority=1,
            entry_kind="expense", created_at=NOW))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(text(f"UPDATE bank_rule SET {column} = {value} WHERE id = :i"), {"i": rid})


def test_the_runtime_login_changes_the_rule_conditions(engine, rt):
    company, leaf = _ids(engine)
    with engine.connect() as conn:
        party = conn.execute(select(m.party.c.id).where(m.party.c.company_id == company)
                             .order_by(m.party.c.id).limit(1)).scalar_one()
    rid = new_id()
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(
            id=rid, company_id=company, name="Office", priority=1,
            entry_kind="expense", created_at=NOW))
    with rt.begin() as conn:
        conn.execute(t.rule.update().where(t.rule.c.id == rid).values(
            active=False, text_match="regex", text="Seen", min_amount="1.00", max_amount="2.00",
            direction="out", entry_kind="transfer", account_id=leaf, party_id=party, memo="x"))
    with engine.connect() as conn:
        stored = conn.execute(select(t.rule).where(t.rule.c.id == rid)).mappings().one()
    assert (stored["active"], stored["text_match"], stored["text"], stored["min_amount"],
            stored["max_amount"], stored["direction"], stored["entry_kind"], stored["account_id"],
            stored["party_id"], stored["memo"], stored["name"], stored["priority"]) == \
        (False, "regex", "Seen", "1.00", "2.00", "out", "transfer", leaf, party, "x", "Office", 1)


@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_deletes_no_rule(engine, rt):
    company, _leaf = _ids(engine)
    rid = new_id()
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(
            id=rid, company_id=company, name="Office", priority=1,
            entry_kind="expense", created_at=NOW))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(text("DELETE FROM bank_rule WHERE id = :i"), {"i": rid})


def test_the_runtime_login_changes_a_statement_status(engine, rt):
    company, leaf = _ids(engine)
    sid = _statement(engine, company, leaf)
    with rt.begin() as conn:
        conn.execute(text("UPDATE bank_statement SET status = 'cancelled' WHERE id = :i"), {"i": sid})
    with engine.connect() as conn:
        assert conn.execute(select(t.statement.c.status).where(t.statement.c.id == sid)).scalar_one() == \
            "cancelled"


@pytest.mark.parametrize("column,value", [("format", "'csv'"), ("file_sha256", "'6'")])
@pytest.mark.postgres_only("roles and grants")
def test_the_runtime_login_changes_no_fixed_statement_column(engine, rt, column, value):
    company, leaf = _ids(engine)
    sid = _statement(engine, company, leaf)
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(text(f"UPDATE bank_statement SET {column} = {value} WHERE id = :i"), {"i": sid})
