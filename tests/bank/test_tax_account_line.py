"""A bank line that pays the tax office is recorded as a tax payment, so the tax report counts it."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.plugins import disable_plugin
from erpclaw_tax.tables_rates import tax_rate


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Tax Line Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _play(engine, owner, action, **fields):
    return _approve(engine, owner, door.act(engine, action, fields, owner))


def _start(engine, owner):
    _play(engine, owner, "add_cash_account")
    _play(engine, owner, "add_bank_account", name="Operating", account_no="4421")
    _play(engine, owner, "record_opening_position", bank_lines=[{"account": "1120", "amount": "5000.00"}])
    _play(engine, owner, "add_tax_rate", name="State sales tax", kind="sale", rate="5")
    _play(engine, owner, "import_statement", account="1120", file_name="november.csv",
          content="date,amount,description,reference\n2026-11-05,-812.40,State revenue office,TAX-1\n"
                  "2026-11-06,-45.50,Office supplies,SEED-9\n")
    with engine.connect() as conn:
        return conn.scalar(select(m.account.c.number).join(
            tax_rate, tax_rate.c.liability_account_id == m.account.c.id).where(tax_rate.c.name == "State sales tax"))


def test_a_line_to_a_tax_account_is_refused_with_the_tax_payment_as_the_next_step(books):
    engine, owner = books
    number = _start(engine, owner)
    out = door.act(engine, "post_line_entry", {"account": "1120", "statement": "november.csv", "line_no": 1,
                                               "entry_kind": "expense", "to_account": number}, owner)
    assert out["kind"] == "refusal" and out["code"] == "tax_account_line", out
    assert out["text"] == (f"{number} holds the tax State sales tax. Record this line with record_tax_payment, "
                           "so the tax report counts it, then match it.")
    assert out["next_action"] == "record_tax_payment"
    assert out["next_fields"] == {"tax": "State sales tax", "amount": "812.40", "date": "2026-11-05",
                                  "account": "1120"}
    # The next step is a card of its own, with the same figures.
    card = door.act(engine, "record_tax_payment", out["next_fields"], owner)
    assert card["kind"] == "card", card


def test_a_line_to_another_account_still_makes_its_card(books):
    engine, owner = books
    _start(engine, owner)
    card = door.act(engine, "post_line_entry", {"account": "1120", "statement": "november.csv", "line_no": 2,
                                                "entry_kind": "expense", "to_account": "6300"}, owner)
    assert card["kind"] == "card", card


def test_with_the_tax_app_off_the_line_makes_its_card_as_before(books):
    engine, owner = books
    number = _start(engine, owner)
    with engine.begin() as conn:
        disable_plugin(conn, "tax")
    card = door.act(engine, "post_line_entry", {"account": "1120", "statement": "november.csv", "line_no": 1,
                                                "entry_kind": "expense", "to_account": number}, owner)
    assert card["kind"] == "card", card
