"""add_account groups: a group takes no postings, and nested groups number below it."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx


def _owner(engine):
    return door.person(engine)


def _add(engine, owner, fields: dict) -> dict:
    card = door.act(engine, "add_account", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _number(engine, name: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(
            m.account.c.name == name).order_by(m.account.c.number)).scalars().first()


def test_add_group_then_a_posting_to_it_is_refused(engine):
    owner = _owner(engine)
    _add(engine, owner, {"name": "Vehicle costs", "parent": "6000", "is_group": True})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        group = dict(conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.name == "Vehicle costs")).mappings().one())
        bank = ledger.account_by_number(ctx, "1100")
        assert group["is_group"] is True
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            ledger.post(ctx, date(2026, 10, 26), "journal", "TEST-GROUP-1", [
                ledger.Line(group["id"], debit=Decimal("10.00")),
                ledger.Line(bank["id"], credit=Decimal("10.00"))])
    assert caught.value.code == "group_account"


def test_new_groups_nest_with_p1_numbering(engine):
    owner = _owner(engine)
    _add(engine, owner, {"name": "Fuel costs", "parent": "6000"})
    assert _number(engine, "Fuel costs") == "6010"
    _add(engine, owner, {"name": "Vehicle costs", "parent": "6000", "is_group": True})
    assert _number(engine, "Vehicle costs") == "6020"
    card = door.act(engine, "add_account", {"name": "Oil", "parent": "Vehicle costs"}, owner)
    assert card["kind"] == "card"
    account_row = next(row for row in card["rows"] if row["label"] == "Account")
    assert account_row["value"] == "6021 Oil"
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _number(engine, "Oil") == "6021"
