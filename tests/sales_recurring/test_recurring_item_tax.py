"""The tax of a repeating invoice: a new schedule, and an item new on one, take the tax that the item holds and store
it; the stored tax is kept at each run. A customer who is exempt keeps the tax that would hold without the
exemption. An empty tax is stored as "no tax" only when its reason is known; when nobody knows why it is empty, the
card of the run says so.

The demo books, with VAT10 (10% on top) and STATE5 (5% on top). A rate of 100.00 is stated on each line.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from erpclaw_core import door
from erpclaw_sales.recurring import recurring, recurring_line

WIRE, BOARD = "Copper Wire", "Circuit Board"
D = Decimal


def _play(engine, owner, action, fields) -> dict:
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _card(engine, owner, action, fields) -> dict:
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    return card


def _warnings(card) -> list[str]:
    return [w for w in card["warnings"] if not w.startswith("The same ")]


def _rows(card) -> list[list[str]]:
    return [[r["label"], r["value"]] for r in card["rows"]]


@pytest.fixture
def owner(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    person = door.person(engine)
    _play(engine, person, "add_tax_rate", {"name": "VAT10", "rate": "10"})
    _play(engine, person, "add_tax_rate", {"name": "STATE5", "rate": "5"})
    return person


def _hold(engine, owner, item: str, *taxes: str) -> None:
    fields = {"items": [item]} | ({"taxes": [{"tax": t} for t in taxes]} if taxes else {"no_tax": True})
    _play(engine, owner, "set_item_tax", fields)


def _line(item: str, quantity="1", **more) -> dict:
    return {"item": item, "quantity": quantity, "rate": "100.00", **more}


def _schedule(engine, owner, *lines, **more) -> str:
    return _play(engine, owner, "create_recurring_invoice",
                 {"customer": "Hooli", "items": list(lines), "unit": "month", "start_date": "2026-12-01",
                  **more})["data"]["number"]


def _stored(engine, number: str) -> list[str | None]:
    """The taxes each line of the schedule stores, in line order: the raw text."""
    with engine.connect() as conn:
        rid = conn.execute(select(recurring.c.id).where(recurring.c.number == number)).scalar_one()
        return list(conn.execute(select(recurring_line.c.taxes).where(
            recurring_line.c.recurring_id == rid).order_by(recurring_line.c.position)).scalars())


def _run_on(engine, owner, monkeypatch, day: str) -> tuple[dict, dict]:
    """Make the invoices due on a day: the card and the answer."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = _card(engine, owner, "make_due_invoices", {"date": day})
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _run_total(posted: dict) -> Decimal:
    return D(posted["data"]["invoices"][0]["total"])


def test_an_item_that_changes_its_tax_later_does_not_change_a_schedule(engine, owner, monkeypatch):
    _hold(engine, owner, WIRE, "VAT10")
    number = _schedule(engine, owner, _line(WIRE))
    stored = _stored(engine, number)
    assert len(stored) == 1 and [e["id"] for e in json.loads(stored[0])] and len(json.loads(stored[0])) == 1

    _hold(engine, owner, WIRE, "STATE5")  # the item holds another tax now

    _, posted = _run_on(engine, owner, monkeypatch, "2026-12-01")
    assert _run_total(posted) == D("110.00")  # the schedule keeps VAT10
    assert _stored(engine, number) == stored


def test_a_new_schedule_says_where_the_tax_of_each_line_came_from(engine, owner):
    _hold(engine, owner, WIRE, "VAT10")
    card = _card(engine, owner, "create_recurring_invoice",
                 {"customer": "Hooli", "items": [_line(WIRE), _line(BOARD)], "unit": "month",
                  "start_date": "2026-12-01"})
    assert _warnings(card) == ["No tax on Circuit Board (line 2). If tax is due, name it and ask for a new card."]
    assert ["No tax", "Circuit Board: no tax is set. Give all items that have no tax yet a tax, or 'no tax', with "
                      "set_item_tax."] in _rows(card)


def test_an_item_new_on_a_schedule_takes_the_tax_of_the_item(engine, owner, monkeypatch):
    _hold(engine, owner, WIRE, "VAT10")
    _hold(engine, owner, BOARD, "STATE5")
    number = _schedule(engine, owner, _line(WIRE))

    # the line of the wire is kept; the board is new, so it takes what the item holds
    changed = _play(engine, owner, "change_recurring_invoice",
                    {"recurring": number, "items": [{"item": WIRE, "quantity": "1", "rate": "100.00"},
                                                    _line(BOARD)]})
    assert D(changed["data"]["total"]) == D("215.00")
    stored = _stored(engine, number)
    assert all(json.loads(text) for text in stored)

    _hold(engine, owner, BOARD)  # no tax held now: the schedule keeps STATE5 at the run
    _, posted = _run_on(engine, owner, monkeypatch, "2026-12-01")
    assert _run_total(posted) == D("215.00")


def test_an_item_new_on_a_schedule_that_holds_no_tax_is_asked_about(engine, owner):
    _hold(engine, owner, WIRE, "VAT10")
    number = _schedule(engine, owner, _line(WIRE))
    card = _card(engine, owner, "change_recurring_invoice",
                 {"recurring": number, "items": [{"item": WIRE, "quantity": "1", "rate": "100.00"}, _line(BOARD)]})
    assert _warnings(card) == ["No tax on Circuit Board (line 2). If tax is due, name it and ask for a new card."]


def test_an_exempt_customer_keeps_the_tax_for_the_day_the_exemption_ends(engine, owner, monkeypatch):
    _hold(engine, owner, WIRE, "VAT10")
    _play(engine, owner, "set_customer_tax_exempt", {"customer": "Hooli", "exempt": True})

    card = _card(engine, owner, "create_recurring_invoice",
                 {"customer": "Hooli", "items": [_line(WIRE)], "unit": "month", "start_date": "2026-12-01"})
    assert ["Tax note", "VAT10 is kept for later. It is not charged while Hooli is exempt."] in _rows(card)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    number = posted["data"]["number"]
    assert D(posted["data"]["total"]) == D("100.00")  # exempt: no tax now
    assert json.loads(_stored(engine, number)[0])  # the tax that would hold is stored

    _, first = _run_on(engine, owner, monkeypatch, "2026-12-01")
    assert _run_total(first) == D("100.00")

    _play(engine, owner, "set_customer_tax_exempt", {"customer": "Hooli", "exempt": False})
    _, second = _run_on(engine, owner, monkeypatch, "2027-01-01")
    assert _run_total(second) == D("110.00")  # the exemption ended: the next run charges it


def test_a_schedule_with_a_known_reason_for_no_tax_stores_it_and_a_run_stays_silent(engine, owner, monkeypatch):
    number = _schedule(engine, owner, _line(WIRE, taxes=[]))  # "no tax" was said
    assert _stored(engine, number) == ["[]"]
    card, posted = _run_on(engine, owner, monkeypatch, "2026-12-01")
    assert _run_total(posted) == D("100.00")
    assert not [w for w in card["warnings"] if "do not know why" in w]

    _hold(engine, owner, BOARD)  # the item holds no tax on purpose: that is a reason too
    other = _schedule(engine, owner, _line(BOARD))
    assert _stored(engine, other) == ["[]"]

    _play(engine, owner, "set_item_tax", {"normal_tax": True, "no_tax": True})  # the books charge no tax as a rule
    normal = _schedule(engine, owner, _line(WIRE))
    assert _stored(engine, normal) == ["[]"]
    card, posted = _run_on(engine, owner, monkeypatch, "2026-12-01")
    assert _run_total(posted) == D("100.00")
    assert not [w for w in card["warnings"] if "do not know why" in w]


def test_an_old_schedule_without_a_reason_is_named_on_the_card_of_its_run(engine, owner, monkeypatch):
    number = _schedule(engine, owner, _line(WIRE))  # nothing says why the tax is empty
    assert _stored(engine, number) == [None]
    with engine.begin() as conn:  # a schedule from before the books kept a reason is stored as this one is
        conn.execute(update(recurring_line).values(taxes=None))

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-01")
    card = _card(engine, owner, "make_due_invoices", {"date": "2026-12-01"})
    assert _warnings(card) == ["Copper Wire has no tax, and the books do not know why. Change the repeating "
                               "invoice to set one."]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert _run_total(posted) == D("100.00")  # the figure is as it was stored

    # changing the schedule sets one: the item now holds a tax, and the line takes it
    _hold(engine, owner, WIRE, "VAT10")
    changed = _play(engine, owner, "change_recurring_invoice",
                    {"recurring": number, "items": [{"item": WIRE, "quantity": "1", "rate": "100.00"}]})
    assert D(changed["data"]["total"]) == D("110.00")


def test_books_that_charge_no_tax_say_nothing_until_they_have_a_sales_tax(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    owner = door.person(engine)
    number = _schedule(engine, owner, _line(WIRE))
    assert _stored(engine, number) == [None]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-01")
    card = _card(engine, owner, "make_due_invoices", {"date": "2026-12-01"})
    assert _warnings(card) == []

    # the books now have a sales tax, and nobody knows why this line has none
    _play(engine, owner, "add_tax_rate", {"name": "VAT10", "rate": "10"})
    later = _card(engine, owner, "make_due_invoices", {"date": "2026-12-01"})
    assert _warnings(later) == ["Copper Wire has no tax, and the books do not know why. Change the repeating "
                                "invoice to set one."]


def _pair(engine, owner) -> None:
    """VAT on (10% on top) and VAT in (10%, in the price) as a pair held by the wire."""
    _play(engine, owner, "add_tax_rate", {"name": "VAT on", "rate": "10", "kind": "sale"})
    _play(engine, owner, "add_tax_rate", {"name": "VAT in", "rate": "10", "kind": "sale", "price_included": True})
    _play(engine, owner, "set_item_tax", {"items": [WIRE], "taxes": [{"tax": "VAT in", "other_form": "VAT on"}],
                                          "price_includes_tax": True})


def test_an_exempt_customer_hears_the_asks_of_the_tax_that_is_kept(engine, owner, monkeypatch):
    _pair(engine, owner)
    fields = {"customer": "Hooli", "items": [_line(WIRE)], "unit": "month", "start_date": "2026-12-01"}
    asked = [w for w in _warnings(_card(engine, owner, "create_recurring_invoice", fields))
             if "is taken as in the price" in w]
    assert len(asked) == 1  # a customer who is not exempt is asked which form it is

    _play(engine, owner, "set_customer_tax_exempt", {"customer": "Hooli", "exempt": True})
    card = _card(engine, owner, "create_recurring_invoice", fields)
    assert [w for w in _warnings(card) if "is taken as in the price" in w] == asked  # and so is an exempt one
    assert ["Tax note", "VAT in is kept for later. It is not charged while Hooli is exempt."] in _rows(card)

    number = door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]
    change = _card(engine, owner, "change_recurring_invoice",
                   {"recurring": number, "items": [{"item": WIRE, "quantity": "2", "rate": "100.00"}]})
    assert not [w for w in _warnings(change) if "exempt: " in w]  # a kept line was not named by the person
    assert ["Tax note", "VAT in is kept for later. It is not charged while Hooli is exempt."] in _rows(change)


def test_two_taxes_kept_for_an_exempt_customer_are_not_charged_and_say_so_in_the_plural(engine, owner):
    _hold(engine, owner, WIRE, "VAT10")
    _hold(engine, owner, BOARD, "STATE5")
    _play(engine, owner, "set_customer_tax_exempt", {"customer": "Hooli", "exempt": True})
    card = _card(engine, owner, "create_recurring_invoice",
                 {"customer": "Hooli", "items": [_line(WIRE), _line(BOARD)], "unit": "month",
                  "start_date": "2026-12-01"})
    assert ["Tax note", "STATE5 and VAT10 are kept for later. They are not charged while Hooli is exempt."] \
        in _rows(card)


def test_an_exempt_schedule_keeps_the_tax_of_a_line_when_another_line_holds_a_tax_that_is_switched_off(
        engine, owner):
    _hold(engine, owner, WIRE, "VAT10")
    _hold(engine, owner, BOARD, "STATE5")
    _play(engine, owner, "set_customer_tax_exempt", {"customer": "Hooli", "exempt": True})
    _play(engine, owner, "change_tax_rate", {"tax": "STATE5", "active": False})
    number = _schedule(engine, owner, _line(WIRE), _line(BOARD))
    first, second = _stored(engine, number)
    assert first and json.loads(first)  # the wire keeps VAT10 for later
    assert second is None  # the switched-off tax of the board does not take the wire's with it
