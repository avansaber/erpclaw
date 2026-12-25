"""The sales tax report names the sales that no tax row holds.

The base of the taxed lines (each line once, a line at 0% too) and the line "Sales without a tax" make up
all the sales of the period before tax: invoices less credit notes. A credit note counts negative, an undo
counts negative on the day of its reversal, a foreign document is worked out in its own money and converted at
its own rate, and a draft and an opening invoice are not in it. Fresh made-up books, through the door.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.db import metadata

TODAY = "2026-11-15"
OCTOBER = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}
NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
WHOLE = {"kind": "from_to", "start": "2026-10-01", "end": "2026-11-30"}
LEFT_OUT = "Not in it: income typed in without an invoice, and the sale of an asset."
PURCHASES = ("Purchases without a tax: 0.00. Not in it: goods received without a bill, and costs booked from a "
             "bank line.")


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Without Tax Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, monkeypatch, "2025-01-01")
        for action, fields in (("add_customer", {"name": "Bright Dental"}),
                               ("add_item", {"name": "Cleaning", "price": "100.00", "kind": "service"}),
                               ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}),
                               ("add_tax_rate", {"name": "VATIN", "kind": "sale", "rate": "20",
                                                 "price_included": True}),
                               ("add_tax_rate", {"name": "ZERO", "kind": "sale", "rate": "0"})):
            _play(eng, owner, action, fields, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _report(eng, owner, period):
    out = door.act(eng, "get_report", {"report": "sales_tax", "period": dict(period)}, owner)
    assert out["kind"] == "read", out
    return out


def _without(out):
    return out["data"]["sales_without_tax"]


def _four_kinds(eng, owner, monkeypatch, day="2026-10-20"):
    """25.00 each: VAT on top (5.00), 0%, no tax, and VAT in the price (4.17 in it): 105.00 owed."""
    posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "25.00", "taxes": ["VAT"]},
                  {"item": "Cleaning", "quantity": "1", "rate": "25.00", "taxes": ["ZERO"]},
                  {"item": "Cleaning", "quantity": "1", "rate": "25.00", "taxes": []},
                  {"item": "Cleaning", "quantity": "1", "rate": "25.00", "taxes": ["VATIN"]}]},
        monkeypatch, day)
    return posted["data"]["number"]


def _stored(eng, number):
    """The invoice's total and its stored rows: (total, tax rows' amounts, one base for each taxed line)."""
    invoice, rows = metadata.tables["sales_invoice"], metadata.tables["tax_line"]
    with eng.connect() as conn:
        inv = conn.execute(select(invoice).where(invoice.c.number == number)).mappings().one()
        lines = conn.execute(select(rows).where(rows.c.voucher_id == inv["id"])).mappings().all()
    bases = {r["line_no"]: Decimal(r["base"]) for r in lines if r["kind"] == "base"}
    return (Decimal(inv["total"]), sum((Decimal(r["amount"]) for r in lines if r["kind"] == "tax"), Decimal(0)),
            bases)


def test_four_kinds_in_one_invoice(books, monkeypatch):
    eng, owner = books
    number = _four_kinds(eng, owner, monkeypatch)
    total, tax, bases = _stored(eng, number)
    assert (total, tax) == (Decimal("105.00"), Decimal("9.17"))
    assert sorted(bases.values()) == [Decimal("20.83"), Decimal("25.00"), Decimal("25.00")]  # the line without a tax has none
    out = _report(eng, owner, OCTOBER)
    assert _without(out) == "25.00"
    # base of the taxed lines (each line once) + without a tax = the invoice before its tax
    assert sum(bases.values()) + Decimal(_without(out)) == total - tax
    assert "Sales without a tax: 25.00." in out["text"], out["text"]
    assert LEFT_OUT in out["text"], out["text"]
    assert PURCHASES in out["text"], out["text"]
    assert {"what": "row", "of": "sales without a tax", "value": "25.00", "currency": "USD"} in out["amounts"]
    # the figures of the taxes did not move: the line at 0% is taxed, so it is not in the line
    rows = {r["tax"]: r for r in out["data"]["rows"]}
    assert (rows["ZERO"]["base"], rows["ZERO"]["collected"]) == ("25.00", "0.00")
    assert (rows["VAT"]["base"], rows["VAT"]["collected"]) == ("25.00", "5.00")
    assert (rows["VATIN"]["base"], rows["VATIN"]["collected"]) == ("20.83", "4.17")
    # a month without sales has none
    assert _without(_report(eng, owner, NOVEMBER)) == "0.00"


def test_a_line_with_two_taxes_counts_once(books, monkeypatch):
    eng, owner = books
    posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "60.00", "taxes": ["VAT", "ZERO"]},
                  {"item": "Cleaning", "quantity": "1", "rate": "15.00", "taxes": []}]},
        monkeypatch, "2026-10-20")
    out = _report(eng, owner, OCTOBER)
    rows = {r["tax"]: r for r in out["data"]["rows"]}
    assert (rows["VAT"]["base"], rows["ZERO"]["base"]) == ("60.00", "60.00")  # per tax, the line is in both
    assert _without(out) == "15.00", posted["data"]


def test_credit_foreign_undo_draft_and_opening(books, monkeypatch):
    eng, owner = books
    october = _four_kinds(eng, owner, monkeypatch)
    plain = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "2", "rate": "20.00"}]}, monkeypatch, "2026-11-05")["data"]["number"]
    _play(eng, owner, "create_credit_note", {
        "invoice": plain, "items": [{"item": "Cleaning", "quantity": "1", "line": 1}]}, monkeypatch, "2026-11-08")
    # 270.00 EUR with VAT and 30.00 EUR with none, at 1.1: 33.00 without a tax, in books money
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "currency": "EUR", "rate": "1.1",
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "270.00", "taxes": ["VAT"]},
                  {"item": "Cleaning", "quantity": "1", "rate": "30.00"}]}, monkeypatch, "2026-11-10")
    # a draft is not a sale yet
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False,
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "99.00"}]}, monkeypatch, "2026-11-12")
    # an opening invoice is an old balance
    old = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "77.00"}]}, monkeypatch, "2026-11-03")["data"]["number"]
    with eng.begin() as conn:
        conn.execute(text("UPDATE sales_invoice SET opening = :yes WHERE number = :n"), {"yes": True, "n": old})
    assert _without(_report(eng, owner, OCTOBER)) == "25.00"
    assert _without(_report(eng, owner, NOVEMBER)) == "53.00"  # 40.00 - 20.00 + 33.00
    # the undo of the October invoice counts on its own day, in November
    _play(eng, owner, "cancel_invoice", {"invoice": october}, monkeypatch, "2026-11-15")
    assert _without(_report(eng, owner, OCTOBER)) == "25.00"
    november = _report(eng, owner, NOVEMBER)
    assert _without(november) == "28.00"  # 53.00 less the 25.00 that came back
    assert _without(_report(eng, owner, WHOLE)) == "53.00"
    assert "Sales without a tax: 28.00." in november["text"], november["text"]
    assert november["data"]["sales_without_tax"] == "28.00"
    # the taxes of the foreign invoice stay what they were
    rows = {r["tax"]: r for r in november["data"]["rows"]}
    assert rows["VAT"]["collected"] == str(Decimal("59.40") - Decimal("5.00"))


def test_a_credit_of_taxed_lines_does_not_move_the_line(books, monkeypatch):
    eng, owner = books
    number = _four_kinds(eng, owner, monkeypatch)
    _play(eng, owner, "create_credit_note", {
        "invoice": number, "items": [{"item": "Cleaning", "quantity": "1", "line": 1},
                                     {"item": "Cleaning", "quantity": "1", "line": 2},
                                     {"item": "Cleaning", "quantity": "1", "line": 4}]}, monkeypatch, "2026-11-08")
    out = _report(eng, owner, NOVEMBER)
    rows = {r["tax"]: r for r in out["data"]["rows"]}
    assert (rows["VAT"]["base"], rows["ZERO"]["base"], rows["VATIN"]["base"]) == ("-25.00", "-25.00", "-20.83")
    assert _without(out) == "0.00"  # the note holds none of the line without a tax
    # then the credit of the line without a tax
    _play(eng, owner, "create_credit_note", {
        "invoice": number, "items": [{"item": "Cleaning", "quantity": "1", "line": 3}]}, monkeypatch, "2026-11-09")
    assert _without(_report(eng, owner, NOVEMBER)) == "-25.00"
    assert _without(_report(eng, owner, WHOLE)) == "0.00"
