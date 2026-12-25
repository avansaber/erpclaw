"""Taxes included in the price share one base on a line: base = net / (1 + the sum of the included rates),
each tax is the base times its rate, and the rounding rest goes to the last included tax in the line's
order, so the taxes add up to net - base. Fresh made-up books, through the door."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
CUSTOMER = "Bright Dental"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Included Tax Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": CUSTOMER}),
                               ("add_item", {"name": "Cleaning", "price": "90.00"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _included_tax(eng, owner, name, rate):
    card = door.act(eng, "add_tax_rate", {"name": name, "kind": "sale", "rate": rate,
                                          "price_included": True}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _invoice_of(eng, owner, price, taxes):
    """Preview and post an invoice of one Cleaning at `price` with the named taxes."""
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "1", "rate": price, "taxes": taxes}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _tax_lines(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Tax"]


def _ledger(posted):
    return [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]]


def _stored(eng, number):
    """The stored tax rows of the invoice: (kind, base, amount), by tax then kind."""
    from erpclaw_core.db import metadata

    line, rate = metadata.tables["tax_line"], metadata.tables["tax_rate"]
    with eng.connect() as conn:
        inv_id = conn.execute(select(t.invoice.c.id).where(t.invoice.c.number == number)).scalar_one()
        rows = conn.execute(select(rate.c.name, line.c.kind, line.c.base, line.c.amount).join(
            rate, rate.c.id == line.c.tax_rate_id).where(
            line.c.voucher_type == "sales_invoice", line.c.voucher_id == inv_id)).all()
    return sorted((name, kind, base, amount) for name, kind, base, amount in rows)


def test_two_included_taxes_of_ten_and_five_on_115_share_a_base_of_100(books):
    eng, owner = books
    _included_tax(eng, owner, "GST10", "10")
    _included_tax(eng, owner, "PST5", "5")
    card, posted = _invoice_of(eng, owner, "115.00", ["GST10", "PST5"])
    rows = _rows(card)
    assert rows["Untaxed"] == "100.00 USD"
    assert rows["Total"] == "115.00 USD"
    assert _tax_lines(card) == ["GST10 on 100.00 = 10.00", "PST5 on 100.00 = 5.00"]
    ledger = _ledger(posted)
    assert ("1200", "debit", "115.00") in ledger
    assert [line for line in ledger if line[0] == "4100"] == [("4100", "credit", "100.00")]
    assert sorted(amount for account, side, amount in ledger
                  if side == "credit" and account != "4100") == ["10.00", "5.00"]
    assert _stored(eng, posted["data"]["number"]) == [
        ("GST10", "base", Decimal("100.00"), Decimal("100.00")),
        ("GST10", "tax", Decimal("100.00"), Decimal("10.00")),
        ("PST5", "base", Decimal("100.00"), Decimal("100.00")),
        ("PST5", "tax", Decimal("100.00"), Decimal("5.00"))]


def test_two_included_taxes_of_thirteen_and_seven_give_the_rest_to_the_last(books):
    eng, owner = books
    _included_tax(eng, owner, "GST13", "13")
    _included_tax(eng, owner, "PST7", "7")
    card, posted = _invoice_of(eng, owner, "100.00", ["PST7", "GST13"])
    rows = _rows(card)
    assert rows["Untaxed"] == "83.33 USD"
    assert rows["Total"] == "100.00 USD"
    # 83.33 x 7% is 5.83; the rest of 0.01 goes to PST7, the last included tax by name
    assert _tax_lines(card) == ["GST13 on 83.33 = 10.83", "PST7 on 83.33 = 5.84"]
    ledger = _ledger(posted)
    assert ("1200", "debit", "100.00") in ledger
    assert [line for line in ledger if line[0] == "4100"] == [("4100", "credit", "83.33")]
    taxes = sorted(Decimal(amount) for account, side, amount in ledger if side == "credit" and account != "4100")
    assert taxes == [Decimal("5.84"), Decimal("10.83")]
    assert sum(taxes) == Decimal("16.67")


def test_one_included_tax_of_ten_on_110_is_as_before(books):
    eng, owner = books
    _included_tax(eng, owner, "VAT10", "10")
    card, posted = _invoice_of(eng, owner, "110.00", ["VAT10"])
    rows = _rows(card)
    assert rows["Untaxed"] == "100.00 USD"
    assert rows["Total"] == "110.00 USD"
    assert _tax_lines(card) == ["VAT10 on 100.00 = 10.00"]
    ledger = _ledger(posted)
    assert ("1200", "debit", "110.00") in ledger
    assert [line for line in ledger if line[0] == "4100"] == [("4100", "credit", "100.00")]
    assert _stored(eng, posted["data"]["number"]) == [
        ("VAT10", "base", Decimal("100.00"), Decimal("100.00")),
        ("VAT10", "tax", Decimal("100.00"), Decimal("10.00"))]


def test_a_zero_tax_included_after_thirteen_and_seven_never_takes_the_rest(books):
    eng, owner = books
    _included_tax(eng, owner, "GST13", "13")
    _included_tax(eng, owner, "PST7", "7")
    _included_tax(eng, owner, "ZERO0", "0")
    card, posted = _invoice_of(eng, owner, "100.00", ["ZERO0", "PST7", "GST13"])
    rows = _rows(card)
    assert rows["Untaxed"] == "83.33 USD"
    assert rows["Total"] == "100.00 USD"
    # ZERO0 is last by name, but a 0% tax takes no rest: the 0.01 goes to PST7, the last one above 0%.
    # The card shows a tax of 0.00 as its own row, as the stored rows below do.
    assert _tax_lines(card) == ["GST13 on 83.33 = 10.83", "PST7 on 83.33 = 5.84", "ZERO0 on 83.33 = 0.00"]
    ledger = _ledger(posted)
    assert ("1200", "debit", "100.00") in ledger
    assert [line for line in ledger if line[0] == "4100"] == [("4100", "credit", "83.33")]
    taxes = sorted(Decimal(amount) for account, side, amount in ledger if side == "credit" and account != "4100")
    assert taxes == [Decimal("5.84"), Decimal("10.83")]
    assert sum(taxes) == Decimal("16.67")
    stored = [row for row in _stored(eng, posted["data"]["number"]) if row[1] == "tax"]
    assert stored == [("GST13", "tax", Decimal("83.33"), Decimal("10.83")),
                      ("PST7", "tax", Decimal("83.33"), Decimal("5.84")),
                      ("ZERO0", "tax", Decimal("83.33"), Decimal("0.00"))]
