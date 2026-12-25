"""A closing counts every books line on or before the statement date.

A bank posting dated on or before the last closing but entered after it still
counts: the books balance at the statement date holds every line on or before
it, and a line that the bank has not shown is on the list "not at the bank
yet". Fresh made-up books, through the door.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from conftest import drop_everything, empty_books

from erpclaw_core import db, door
from erpclaw_core import setup

JAN_CSV = "date,amount,description,reference\n2026-01-10,100.00,Jan payment,PAY-JAN\n"
FEB_CSV = "date,amount,description,reference\n2026-02-10,1000.00,Feb payment,PAY-FEB\n"


@pytest.fixture
def fresh():
    eng = empty_books()
    try:
        setup.create_company(eng, "Fresh Co")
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


def _setup_january(engine, owner) -> None:
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    _approve(engine, owner, door.act(
        engine, "add_bank_account",
        {"name": "Savings ··4421", "account_no": "··4421"}, owner))
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "1120", "amount": "5000.00"}],
        "supplier_lines": [{"supplier": "City Power", "amount": "500.00"}]}, owner))
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "100.00",
        "date": "2026-01-10", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv", "content": JAN_CSV}, owner))
    card = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5100.00"}, owner)
    assert card["kind"] == "card", card
    posted = _approve(engine, owner, card)
    assert posted["data"]["difference"] == "0.00", posted


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _february(engine, owner) -> None:
    _setup_january(engine, owner)
    # Entered after the January closing, dated before it; the bank never showed it.
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "200.00",
        "date": "2026-01-28", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "1000.00",
        "date": "2026-02-10", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "february.csv", "content": FEB_CSV}, owner))


def test_backdated_line_is_on_the_list_of_the_next_closing(fresh):
    engine, owner = fresh
    _february(engine, owner)
    card = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "february.csv",
        "statement_date": "2026-02-28", "closing_balance": "6100.00"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    # Books balance at 28 Feb is 5000 + 100 + 200 + 1000 = 6300; the bank has not shown the 200.00: 6100.
    assert rows["Start"]["value"] == "5,100.00", card["rows"]
    assert rows["Books total"]["value"] == "+1,200.00, 2 lines", card["rows"]
    assert rows["Difference"]["value"] == "0.00", card["rows"]
    # a deposit not at the bank after 10 days stands under a heading of its own
    assert [row for row in card["rows"] if row["label"] == "Not at the bank yet"] == []
    [listed] = [row["value"] for row in card["rows"] if row["label"] == "Look at these"]
    assert listed.startswith("28 Jan PAY-") and listed.endswith(" +200.00, 31 days"), listed
    assert rows["Total of the list"]["value"] == "+200.00, 1 line", card["rows"]
    posted = _approve(engine, owner, card)
    assert (posted["data"]["difference"], posted["data"]["closed"]) == ("0.00", True), posted


def test_explain_difference_lists_backdated_line(fresh):
    engine, owner = fresh
    _february(engine, owner)
    answered = door.act(engine, "explain_difference", {
        "account": "1120", "statement": "february.csv",
        "closing_balance": "6100.00"}, owner)
    assert answered["kind"] == "read", answered
    data = answered["data"]
    assert (data["statement_date"], data["start"], data["books_total"], data["closing"],
            data["difference"]) == ("2026-02-28", "5100.00", "1200.00", "6100.00", "0.00"), data
    amounts = [(a["of"], a["value"]) for a in answered["amounts"]]
    assert ("difference", "0.00") in amounts, answered["amounts"]
    assert [(x["date"], x["amount"]) for x in data["not_at_the_bank_yet"]] == [("2026-01-28", "200.00")], data
