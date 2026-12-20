"""The bank rule's checks and defaults, and the fed line's id.

Each check refuses with its own name; a rule left to its defaults reads back
active, matching by containment, open to both directions, with an empty memo.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_bank import tables as t
from erpclaw_core import models as m
from erpclaw_core.common import new_id

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id).where(
            m.company.c.name == "Stark Manufacturing")).scalar_one()


def _account(engine, company: str, number: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == company, m.account.c.number == number)).scalar_one()


def _party(engine, company: str, name: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == company, m.party.c.name == name)).scalar_one()


def _rule(company: str, name: str = "Office", priority: int = 1, **over) -> dict:
    values = {"id": new_id(), "company_id": company, "name": name, "priority": priority,
              "entry_kind": "expense", "created_at": NOW}
    values.update(over)
    return values


def _refuses(engine, values: dict, match: str) -> None:
    if match.startswith("uq_"):
        match = f"(?:{match}|UNIQUE constraint failed)"
    elif match.startswith("fk_"):
        match = f"(?:{match}|FOREIGN KEY constraint failed)"
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match=match):
            conn.execute(t.rule.insert().values(**values))


def test_a_rule_left_to_its_defaults_reads_them_back(engine):
    company = _company(engine)
    row = _rule(company)
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(**row))
    with engine.connect() as conn:
        stored = conn.execute(select(t.rule).where(t.rule.c.id == row["id"])).mappings().one()
    assert (stored["active"], stored["text_match"], stored["text"], stored["min_amount"],
            stored["max_amount"], stored["direction"], stored["memo"]) == \
        (True, "contains", None, None, None, "any", "")


def test_a_rule_may_name_an_account_a_party_and_bounds(engine):
    company = _company(engine)
    account = _account(engine, company, "6300")
    party = _party(engine, company, "Acme Corporation")
    row = _rule(company, name="Elm", priority=2, text_match="not_contains", text="refund",
                min_amount="10.00", max_amount="100.00", direction="out",
                entry_kind="payment", account_id=account, party_id=party, memo="Elm bills")
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(**row))
    with engine.connect() as conn:
        stored = conn.execute(select(t.rule).where(t.rule.c.id == row["id"])).mappings().one()
    assert (stored["text"], stored["min_amount"], stored["max_amount"], stored["account_id"],
            stored["party_id"], stored["memo"]) == \
        ("refund", "10.00", "100.00", account, party, "Elm bills")


@pytest.mark.parametrize("column,match", [("min_amount", "ck_bank_rule_min_amount"),
                                          ("max_amount", "ck_bank_rule_max_amount")])
@pytest.mark.parametrize("bound", ["-1.00", "-0.01", "10.555", "10.5x", "ten", "", "01.00"])
def test_a_bound_that_is_negative_not_decimal_or_past_two_places_refuses(engine, column, bound, match):
    _refuses(engine, _rule(_company(engine), **{column: bound}), match)


@pytest.mark.parametrize("bound", ["0", "0.00", "10", "10.5", "10.05", "999999999999.99"])
def test_a_plain_bound_of_at_most_two_places_stores(engine, bound):
    company = _company(engine)
    row = _rule(company, min_amount=bound, max_amount="999999999999.99")
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(**row))


def test_a_min_above_its_max_refuses_and_an_equal_pair_stores(engine):
    company = _company(engine)
    _refuses(engine, _rule(company, name="High", min_amount="100.00", max_amount="99.99"),
             "ck_bank_rule_min_max")
    row = _rule(company, name="Even", min_amount="9", max_amount="10.00")
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(**row))


@pytest.mark.parametrize("column,value,match", [("text_match", "starts_with", "ck_bank_rule_text_match"),
                                                ("direction", "up", "ck_bank_rule_direction"),
                                                ("entry_kind", "refund", "ck_bank_rule_entry_kind")])
def test_an_unknown_match_direction_or_kind_refuses(engine, column, value, match):
    _refuses(engine, _rule(_company(engine), **{column: value}), match)


@pytest.mark.parametrize("priority", [0, -1])
def test_a_priority_below_one_refuses(engine, priority):
    _refuses(engine, _rule(_company(engine), priority=priority), "ck_bank_rule_priority")


def test_a_second_rule_of_one_name_or_one_priority_refuses(engine):
    company = _company(engine)
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(**_rule(company, name="First", priority=1)))
    _refuses(engine, _rule(company, name="First", priority=2), "uq_bank_rule_name")
    _refuses(engine, _rule(company, name="Second", priority=1), "uq_bank_rule_priority")


@pytest.mark.postgres_only("more than one company in one books file")
def test_a_rule_for_another_company_may_reuse_a_name_and_a_priority(engine):
    from erpclaw_core.setup import create_company

    first = _company(engine)
    second = create_company(engine, "Second Co")
    with engine.begin() as conn:
        conn.execute(t.rule.insert().values(**_rule(first, name="Shared", priority=1)))
        conn.execute(t.rule.insert().values(**_rule(second, name="Shared", priority=1)))


def test_a_rule_naming_no_account_or_party_refuses(engine):
    company = _company(engine)
    _refuses(engine, _rule(company, account_id=new_id()), "fk_bank_rule_account")
    _refuses(engine, _rule(company, party_id=new_id()), "fk_bank_rule_party")


def test_a_fed_line_keeps_its_id_and_a_file_line_stays_empty(engine):
    company = _company(engine)
    leaf = _account(engine, company, "1100")
    statement = {"id": new_id(), "company_id": company, "account_id": leaf, "name": "feed-1100-1",
                 "format": "feed", "currency": "USD", "statement_date": date(2026, 11, 30),
                 "start_balance": None, "end_balance": None, "total_amount": Decimal("8.00"),
                 "line_count": 2, "file_sha256": "4" * 64, "status": "draft",
                 "operation_key": None, "created_at": NOW}
    fed = {"id": new_id(), "company_id": company, "statement_id": statement["id"], "currency": "USD",
           "line_no": 1, "line_date": date(2026, 11, 29), "amount": Decimal("20.00"),
           "description": "Transfer in", "number": None, "reference": None, "party_id": None,
           "status": "unmatched", "ofx_info": None, "feed_line_id": "bridge-line-1"}
    filed = dict(fed, id=new_id(), line_no=2, line_date=date(2026, 11, 30), amount=Decimal("-12.00"),
                 description="Monthly fee", feed_line_id=None)
    with engine.begin() as conn:
        conn.execute(t.statement.insert().values(**statement))
        conn.execute(t.statement_line.insert().values(**fed))
        conn.execute(t.statement_line.insert().values(**filed))
    with engine.connect() as conn:
        rows = list(conn.execute(select(t.statement_line.c.line_no, t.statement_line.c.feed_line_id)
                                 .where(t.statement_line.c.statement_id == statement["id"])
                                 .order_by(t.statement_line.c.line_no)).mappings())
    assert [(r["line_no"], r["feed_line_id"]) for r in rows] == [(1, "bridge-line-1"), (2, None)]
