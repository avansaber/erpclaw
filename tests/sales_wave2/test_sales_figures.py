"""The sales figures say what they are and count every submitted invoice.

`sales` and `top_customers` say "before tax", so a taxed invoice counts at its untaxed figure, not at
the tax-inclusive total. Every submitted invoice counts whatever its payment status (a write-off or a
credit note to zero no longer drops it), and a credit note subtracts, as ERPNext's sales register does.
Fresh made-up books, through the door.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Sales Figures Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        for action, fields in (("add_customer", {"name": "Bright Dental"}),
                               ("add_customer", {"name": "Hill Clinic"}),
                               ("add_item", {"name": "Cleaning", "price": "50.00", "kind": "service"}),
                               ("add_item", {"name": "Checkup", "price": "90.00", "kind": "service"}),
                               ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}),
                               ("add_tax_rate", {"name": "INCL", "kind": "sale", "rate": "20",
                                                 "price_included": True})):
            _play(eng, owner, action, fields, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _metric(eng, owner, name):
    out = door.act(eng, "get_metric", {"metric": name, "period": dict(NOVEMBER)}, owner)
    assert out["kind"] == "read", out
    return out


def _invoice(eng, owner, monkeypatch, customer, item, quantity, taxes=()):
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": customer,
        "items": [{"item": item, "quantity": quantity, "taxes": list(taxes)}]}, monkeypatch)
    return posted["data"]["number"]


def test_sales_and_top_customers_are_before_tax(books, monkeypatch):
    """270.00 net plus 54.00 VAT counts 270.00, as the basis says; an included tax comes off too."""
    eng, owner = books
    _invoice(eng, owner, monkeypatch, "Bright Dental", "Checkup", "3", ["VAT"])   # 270.00 + 54.00
    _invoice(eng, owner, monkeypatch, "Hill Clinic", "Checkup", "1", ["INCL"])    # 90.00 = 75.00 + 15.00
    sales = _metric(eng, owner, "sales")
    assert "before tax" in sales["text"], sales["text"]
    assert sales["data"]["value"] == "345.00", sales
    top = _metric(eng, owner, "top_customers")
    assert top["data"]["value"] == "345.00", top
    assert [(r["name"], r["value"]) for r in top["data"]["rows"]] == [
        ("Bright Dental", "270.00"), ("Hill Clinic", "75.00")]


def test_written_off_and_credited_invoices_count_and_credits_subtract(books, monkeypatch):
    """INV-1 100.00 written off in full, INV-2 200.00 with a credit note of 50.00, INV-3 200.00
    credited in full. The sales figure is 500.00 less 250.00 of credits, 250.00, as the ledger's Sales less Sales
    Returns; three invoices were issued."""
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "Bright Dental", "Cleaning", "2")
    second = _invoice(eng, owner, monkeypatch, "Hill Clinic", "Cleaning", "4")
    third = _invoice(eng, owner, monkeypatch, "Hill Clinic", "Cleaning", "4")
    _play(eng, owner, "write_off_invoice", {"invoice": first, "amount": "100.00"}, monkeypatch)
    _play(eng, owner, "create_credit_note",
          {"invoice": second, "items": [{"item": "Cleaning", "quantity": "1"}]}, monkeypatch)
    _play(eng, owner, "create_credit_note",
          {"invoice": third, "items": [{"item": "Cleaning", "quantity": "4"}]}, monkeypatch)
    sales = _metric(eng, owner, "sales")
    assert sales["data"]["value"] == "250.00", sales
    assert "sum of 3 invoices less 2 credit notes" in sales["text"], sales["text"]
    top = _metric(eng, owner, "top_customers")
    assert top["data"]["value"] == "250.00", top
    assert [(r["name"], r["value"]) for r in top["data"]["rows"]] == [
        ("Hill Clinic", "150.00"), ("Bright Dental", "100.00")]
    count = _metric(eng, owner, "invoice_count")
    assert count["data"]["value"] == "3", count


def test_a_part_write_off_keeps_the_sale_and_a_taxed_credit_subtracts_before_tax(books, monkeypatch):
    """The write-off amount never moves the figure (99.99 or 100.00, the sale stands); a taxed credit note takes
    off its untaxed figure only."""
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "Bright Dental", "Cleaning", "2")
    taxed = _invoice(eng, owner, monkeypatch, "Hill Clinic", "Checkup", "3", ["VAT"])   # 270.00 + 54.00
    _play(eng, owner, "write_off_invoice", {"invoice": first, "amount": "99.99"}, monkeypatch)
    _play(eng, owner, "create_credit_note",
          {"invoice": taxed, "items": [{"item": "Checkup", "quantity": "1"}]}, monkeypatch)  # 90.00 + 18.00
    sales = _metric(eng, owner, "sales")
    assert sales["data"]["value"] == "280.00", sales
    count = _metric(eng, owner, "invoice_count")
    assert count["data"]["value"] == "2", count


def test_drafts_and_cancelled_invoices_stay_out(books, monkeypatch):
    eng, owner = books
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "1"}], "submit": False},
          monkeypatch)
    cancelled = _invoice(eng, owner, monkeypatch, "Bright Dental", "Cleaning", "3")
    _play(eng, owner, "cancel_invoice", {"invoice": cancelled}, monkeypatch)
    _invoice(eng, owner, monkeypatch, "Hill Clinic", "Cleaning", "2")
    sales = _metric(eng, owner, "sales")
    assert sales["data"]["value"] == "100.00", sales
    assert "sum of 1 invoice" in sales["text"], sales["text"]
    count = _metric(eng, owner, "invoice_count")
    assert count["data"]["value"] == "1", count
