"""New lines on a repeating invoice keep the taxes of the items that stay.

The demo books with three sales taxes. The schedule's total is its per-invoice figure, so it shows what a change
keeps: a line of an item already billed keeps that item's taxes unless the change names others or none.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_sales.recurring import recurring_line

DAY = "2026-12-01"
WIRE, BEAM = "Copper Wire", "Circuit Board"


def _play(engine, owner, action, fields):
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def owner(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    person = door.person(engine)
    _play(engine, person, "add_tax_rate", {"name": "VAT10", "rate": "10"})
    _play(engine, person, "add_tax_rate", {"name": "STATE5", "rate": "5"})
    _play(engine, person, "add_tax_rate", {"name": "LEVY2", "fixed": "2.00"})
    return person


def _item(item, quantity, **more):
    return {"item": item, "quantity": quantity, "rate": "100.00", **more}


def _schedule(engine, owner, *items, **more) -> str:
    return _play(engine, owner, "create_recurring_invoice",
                 {"customer": "Hooli", "items": list(items), "unit": "month", "start_date": DAY,
                  **more})["data"]["number"]


def _change(engine, owner, number, *items) -> Decimal:
    return Decimal(_play(engine, owner, "change_recurring_invoice",
                         {"recurring": number, "items": list(items)})["data"]["total"])


def test_new_lines_keep_the_taxes_of_the_items_that_stay(engine, owner):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10", "STATE5"]), _item(BEAM, "3", taxes=["LEVY2"]))

    # wire 500.00 + 50.00 + 25.00; one beam 100.00 + 2.00
    total = _change(engine, owner, number, _item(WIRE, "5"), _item(BEAM, "1"))

    assert total == Decimal("677.00")


def test_new_lines_name_other_taxes_or_none(engine, owner):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]), _item(BEAM, "3", taxes=["LEVY2"]))

    total = _change(engine, owner, number, _item(WIRE, "2", taxes=[]), _item(BEAM, "1", taxes=["STATE5"]))

    assert total == Decimal("305.00")


def test_an_item_new_to_the_schedule_takes_only_what_is_named(engine, owner):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]))

    total = _change(engine, owner, number, _item(WIRE, "2"), _item(BEAM, "1"))

    assert total == Decimal("320.00")


def test_new_lines_of_a_foreign_schedule_keep_the_tax(engine, owner):
    _play(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.1", "date": "2026-11-15"})
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]), currency="EUR")

    assert _change(engine, owner, number, _item(WIRE, "3")) == Decimal("330.00")


def _card(engine, owner, number, *items) -> dict:
    return door.act(engine, "change_recurring_invoice", {"recurring": number, "items": list(items)}, owner)


@pytest.mark.parametrize("items", [[(WIRE, "1"), (WIRE, "2")], [(WIRE, "1")]], ids=["other-order", "one-line-left"])
def test_an_item_on_lines_with_different_taxes_is_asked_about(engine, owner, items):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]), _item(WIRE, "1"))

    out = _card(engine, owner, number, *[_item(item, quantity) for item, quantity in items])

    assert out["kind"] != "card", out
    assert ("Copper Wire is on lines with different taxes (VAT10; none). Name the taxes for this line, or [] "
            "for none.") in out["text"]
    assert _change(engine, owner, number, _item(WIRE, "1", taxes=[]), _item(WIRE, "2", taxes=["VAT10"])) == Decimal(
        "320.00")


def test_the_change_card_shows_the_tax_rows_and_each_kept_tax(engine, owner):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]), _item(BEAM, "3", taxes=["LEVY2"]))

    card = _card(engine, owner, number, _item(WIRE, "5"), _item(BEAM, "1", taxes=["STATE5"]))

    assert [row["value"] for row in card["rows"] if row["label"] == "Tax"] == [
        "STATE5 on 100.00 = 5.00", "VAT10 on 500.00 = 50.00"]
    assert {p["field"]: p["value"] for p in card["filled_in"]} == {"items.0.taxes": "VAT10"}


def test_a_renamed_tax_stays_on_a_repeating_invoice(engine, owner):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]))
    _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "name": "Sales VAT"})

    assert _change(engine, owner, number, _item(WIRE, "3")) == Decimal("330.00")


def test_a_switched_off_tax_of_a_repeating_invoice_is_not_replaced_by_a_near_name(engine, owner):
    _play(engine, owner, "add_tax_rate", {"name": "VAT12", "rate": "12"})
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]))
    _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "active": False})

    out = _card(engine, owner, number, _item(WIRE, "3"))

    assert out["kind"] != "card", out
    assert "has the tax VAT10, which is switched off or not valid on 01 Dec 2026." in out["text"]


def test_an_exempt_customers_schedule_is_not_stopped_by_a_switched_off_tax(engine, owner):
    number = _schedule(engine, owner, _item(WIRE, "2", taxes=["VAT10"]))
    _play(engine, owner, "set_customer_tax_exempt", {"customer": "Hooli", "exempt": True})
    _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "active": False})

    assert _change(engine, owner, number, _item(WIRE, "3")) == Decimal("300.00")


def _as_stored_before(engine, name):
    """Give the schedule's lines a tax held by name as said, as lines saved before they kept ids."""
    with engine.begin() as conn:
        conn.execute(recurring_line.update().values(taxes=json.dumps([name])))


def _stored(engine) -> list:
    with engine.connect() as conn:
        return conn.execute(select(recurring_line.c.taxes)).scalars().all()


def _old_schedule(engine, owner, stored) -> str:
    _play(engine, owner, "add_tax_rate", {"name": "VAT12", "rate": "12"})
    number = _schedule(engine, owner, _item(WIRE, "1", taxes=["VAT10"]))
    _as_stored_before(engine, stored)
    return number


def _make(engine, owner, monkeypatch) -> dict:
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    return door.act(engine, "make_due_invoices", {"date": DAY}, owner)


@pytest.mark.parametrize("stored", ["VAT10", "vat 10", "VAT"], ids=["exact", "case-and-space", "short"])
def test_an_old_stored_tax_name_is_never_taken_for_another_tax(engine, owner, stored):
    number = _old_schedule(engine, owner, stored)
    if stored != "VAT":
        _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "active": False})

    out = _card(engine, owner, number, _item(WIRE, "2"))

    assert out["kind"] != "card", out
    assert f"has the tax {stored}, which is switched off or not valid on 01 Dec 2026." in out["text"]
    assert _stored(engine) == [json.dumps([stored])]


@pytest.mark.parametrize("stored", ["VAT10", "vat 10"], ids=["exact", "case-and-space"])
def test_an_old_stored_name_of_a_usable_tax_still_runs_and_a_change_keeps_its_id(engine, owner, monkeypatch, stored):
    number = _old_schedule(engine, owner, stored)

    assert _change(engine, owner, number, _item(WIRE, "2")) == Decimal("220.00")
    assert "id" in json.loads(_stored(engine)[0])[0]
    _as_stored_before(engine, stored)
    card = _make(engine, owner, monkeypatch)

    assert card["kind"] == "card", card
    assert "220.00" in json.dumps(card) and "224.00" not in json.dumps(card)


def test_a_due_run_with_a_short_old_name_is_told_and_the_others_are_made(engine, owner, monkeypatch):
    number = _old_schedule(engine, owner, "VAT")
    with engine.connect() as conn:
        old = conn.execute(select(recurring_line.c.id)).scalar_one()
    _schedule(engine, owner, _item(BEAM, "1", taxes=["VAT12"]))
    with engine.begin() as conn:
        conn.execute(recurring_line.update().where(recurring_line.c.id == old).values(taxes=json.dumps(["VAT"])))

    card = _make(engine, owner, monkeypatch)

    assert card["kind"] == "card", card
    words = json.dumps(card)
    assert f"{WIRE} has the tax VAT, which is switched off or not valid on 01 Dec 2026" in words, words
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert "112.00" in json.dumps(posted) and number not in posted["text"]


def test_an_old_name_that_fits_a_switched_off_tax_is_not_taken_for_one_that_differs_by_a_space(engine, owner,
                                                                                               monkeypatch):
    number = _old_schedule(engine, owner, "VAT10")
    _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "active": False})
    _play(engine, owner, "add_tax_rate", {"name": "VAT 10", "rate": "15"})

    out = _card(engine, owner, number, _item(WIRE, "2"))

    assert out["kind"] != "card", out
    assert "has the tax VAT10, which is switched off or not valid on 01 Dec 2026." in out["text"]
    made = json.dumps(_make(engine, owner, monkeypatch))
    assert f"{WIRE} has the tax VAT10, which is switched off or not valid on 01 Dec 2026" in made, made
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    assert _change(engine, owner, number, _item(WIRE, "2", taxes=["VAT 10"])) == Decimal("230.00")


def test_the_list_shows_no_total_for_a_schedule_whose_run_is_refused(engine, owner):
    number = _old_schedule(engine, owner, "VAT10")
    listed = door.act(engine, "list_recurring_invoices", {}, owner)
    assert listed["data"]["rows"][0]["total"] == "110.00" and listed["data"]["rows"][0]["cannot"] is None
    _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "active": False})

    listed = door.act(engine, "list_recurring_invoices", {}, owner)

    why = f"{WIRE} has the tax VAT10, which is switched off or not valid on 01 Dec 2026; change the schedule's taxes"
    assert (listed["data"]["rows"][0]["total"], listed["data"]["rows"][0]["cannot"]) == (None, why)
    assert f"cannot be made: {why}" in listed["text"]
    assert "112.00" not in listed["text"] and "110.00" not in listed["text"]
    _change(engine, owner, number, _item(WIRE, "1", taxes=["VAT12"]))
    assert door.act(engine, "list_recurring_invoices", {}, owner)["data"]["rows"][0]["total"] == "112.00"


def test_the_list_says_why_an_ended_schedule_has_no_total(engine, owner, monkeypatch):
    number = _schedule(engine, owner, _item(WIRE, "1", taxes=["VAT10"]), max_count=1)
    made = _make(engine, owner, monkeypatch)
    posted = door.approve(engine, made["card_id"], made["digest"], owner)
    assert posted["kind"] == "posted", posted
    _play(engine, owner, "change_tax_rate", {"tax": "VAT10", "active": False})

    row = door.act(engine, "list_recurring_invoices", {}, owner)["data"]["rows"][0]

    assert (row["number"], row["state"], row["next_run"]) == (number, "ended", None)
    assert (row["total"], row["cannot"]) == (None, (
        f"{WIRE} has the tax VAT10, which is switched off or not valid on 01 Dec 2026; change the schedule's taxes"))
