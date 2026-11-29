"""An unmatched tax name comes back with the active taxes of the document's kind, valid on the document's
day, as choices (rule 8). An invoice or a credit note offers sale and both taxes; a bill offers purchase and both.
The books never guess which tax was meant (rule 6): the person picks. A tax of the other kind, named exactly,
keeps its own refusal. Fresh made-up books, through the door and through `tax.compute` as sales and bills call it.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_purchases import bill_tax
from erpclaw_sales import service as sales_service

TODAY = "2026-11-15"
CUSTOMER = "Hooli"
SUPPLIER = "City Power"

SALE_CHOICES = ["ANY-2", "OH-ST-6", "VAT"]
PURCHASE_CHOICES = ["ANY-2", "OH-PT-6"]


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _posted(eng, owner, "set_up_company", {
            "name": "Tax Choices Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _posted(eng, owner, "add_customer", {"name": CUSTOMER})
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_item", {"name": "Cleaning", "price": "90.00"})
    except BaseException:
        drop_everything(eng)
        eng.dispose()
        raise
    return eng, owner


@pytest.fixture
def books(monkeypatch):
    """Taxes of every kind on 15 Nov 2026: live ones, one ended, ones that start later, one switched off, and one
    name in two versions (VAT changes rate tomorrow)."""
    eng, owner = _books(monkeypatch)
    try:
        for fields in (
                {"name": "OH-ST-6", "kind": "sale", "rate": "6"},
                {"name": "OH-PT-6", "kind": "purchase", "rate": "6"},
                {"name": "ANY-2", "kind": "both", "rate": "2"},
                {"name": "VAT", "kind": "sale", "rate": "20"},
                {"name": "OLD-S", "kind": "sale", "rate": "5", "start": "2026-01-01", "end": "2026-01-31"},
                {"name": "OLD-P", "kind": "purchase", "rate": "5", "start": "2026-01-01", "end": "2026-01-31"},
                {"name": "NEXT-S", "kind": "sale", "rate": "7", "start": "2026-12-01"},
                {"name": "NEXT-P", "kind": "purchase", "rate": "7", "start": "2026-12-01"},
                {"name": "OFF-B", "kind": "both", "rate": "3"}):
            _posted(eng, owner, "add_tax_rate", fields)
        _posted(eng, owner, "change_tax_rate", {"tax": "VAT", "rate": "21", "start": "2026-11-16"})
        _posted(eng, owner, "change_tax_rate", {"tax": "OFF-B", "active": False})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _door_choices(names):
    return [{"label": n, "fields": {"tax": n}} for n in names]


def _invoice(eng, owner, taxes):
    return door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Cleaning", "quantity": "3", "taxes": taxes}]}, owner)


def _bill(eng, owner, taxes):
    return door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00", "taxes": taxes}],
        "date": "2026-11-10", "due_date": "2026-12-10"}, owner)


def _compute_refusal(eng, document: str, day: str, said: str) -> Refusal:
    """`tax.compute` as sales (invoice, credit note) or purchases (bill) call it, with one unmatched name."""
    caller = "purchases" if document == "bill" else "sales"
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as e:
            call_service(ctx, caller, "tax.compute", {
                "customer_id": None, "document": document, "date": day, "currency": "USD",
                "lines": [{"line": 1, "net": "100.00", "quantity": "1", "taxes": [said]}]})
    return e.value


# ---------- the compute path: the one an unmatched name from the model reaches ----------

def test_invoice_unmatched_tax_offers_sale_and_both_taxes(books):
    eng, owner = books
    out = _invoice(eng, owner, ["sales tax"])
    assert out["kind"] == "refusal" and out["code"] == "tax_unknown", out
    assert out["text"] == "I can't find a tax called 'sales tax'."
    assert out["field"] == "tax"
    assert out["choices"] == _door_choices(SALE_CHOICES)


def test_bill_unmatched_tax_offers_purchase_and_both_taxes(books):
    eng, owner = books
    out = _bill(eng, owner, ["purchase tax"])
    assert out["kind"] == "refusal" and out["code"] == "tax_unknown", out
    assert out["text"] == "I can't find a tax called 'purchase tax'."
    assert out["field"] == "tax"
    assert out["choices"] == _door_choices(PURCHASE_CHOICES)


@pytest.mark.parametrize("document, expected", [
    ("invoice", SALE_CHOICES), ("credit_note", SALE_CHOICES), ("bill", PURCHASE_CHOICES)])
def test_compute_refusal_carries_options_field_and_choices(books, document, expected):
    eng, _ = books
    refused = _compute_refusal(eng, document, TODAY, "Nope")
    assert refused.code == "tax_unknown"
    assert refused.message == "I can't find a tax called 'Nope'."
    assert refused.options == expected
    assert refused.data == {"field": "tax", "choices": [{"label": n, "ref": n} for n in expected]}


def test_choices_hold_on_the_document_day_not_today(books):
    """A tax that has ended or starts later is no choice; the document's own day decides, and a name in two
    versions is offered once."""
    eng, _ = books
    assert _compute_refusal(eng, "invoice", "2026-01-15", "Nope").options == ["ANY-2", "OH-ST-6", "OLD-S", "VAT"]
    assert _compute_refusal(eng, "credit_note", "2026-12-05", "Nope").options == [
        "ANY-2", "NEXT-S", "OH-ST-6", "VAT"]
    assert _compute_refusal(eng, "bill", "2026-01-15", "Nope").options == ["ANY-2", "OH-PT-6", "OLD-P"]
    assert _compute_refusal(eng, "bill", "2026-12-05", "Nope").options == ["ANY-2", "NEXT-P", "OH-PT-6"]


def test_no_tax_of_the_kind_valid_is_no_choices(monkeypatch):
    """Nothing of the document's kind is valid that day: the refusal says so and offers nothing of the other
    kind."""
    eng, owner = _books(monkeypatch)
    try:
        _posted(eng, owner, "add_tax_rate", {"name": "OH-PT-6", "kind": "purchase", "rate": "6"})
        out = _invoice(eng, owner, ["sales tax"])
        assert out["kind"] == "refusal" and out["code"] == "tax_unknown", out
        assert out["choices"] == []
    finally:
        drop_everything(eng)
        eng.dispose()


def test_other_kind_named_exactly_keeps_its_own_refusal(books):
    eng, owner = books
    out = _invoice(eng, owner, ["OH-PT-6"])
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "tax_not_for_sale", "OH-PT-6 is a purchase tax; it cannot go on an invoice.")
    out = _bill(eng, owner, ["OH-ST-6"])
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "tax_not_for_purchase", "OH-ST-6 is a sales tax; it cannot go on a bill.")
    assert _compute_refusal(eng, "credit_note", TODAY, "OH-PT-6").code == "tax_not_for_sale"


def test_a_choice_picked_goes_through(books):
    """Each choice is a tax the document takes: sending its fields gives a card."""
    eng, owner = books
    for name in SALE_CHOICES:
        assert _invoice(eng, owner, [name])["kind"] == "card", name
    for name in PURCHASE_CHOICES:
        assert _bill(eng, owner, [name])["kind"] == "card", name


# ---------- seed tax-ready, 15 Nov 2026 ----------

def test_owner_test_50_plus_sales_tax_offers_the_sales_tax(monkeypatch):
    """The tax-ready seed's taxes: OH-ST-6 for sales, OH-PT-6 for purchases. "plus sales tax" reaches the books as
    taxes ["sales tax"]: the books answer with OH-ST-6 as the one choice, and picking it gives the card."""
    eng, owner = _books(monkeypatch)
    try:
        _posted(eng, owner, "add_tax_rate", {"name": "OH-ST-6", "kind": "sale", "rate": "6"})
        _posted(eng, owner, "add_tax_rate", {"name": "OH-PT-6", "kind": "purchase", "rate": "6"})
        out = _invoice(eng, owner, ["sales tax"])
        assert out["kind"] == "refusal" and out["code"] == "tax_unknown", out
        assert out["field"] == "tax"
        assert out["choices"] == [{"label": "OH-ST-6", "fields": {"tax": "OH-ST-6"}}]
        card = _invoice(eng, owner, [out["choices"][0]["fields"]["tax"]])
        assert card["kind"] == "card", card
        assert [row["value"] for row in card["rows"] if row["label"] == "Tax"] == ["OH-ST-6 on 270.00 = 16.20"]
    finally:
        drop_everything(eng)
        eng.dispose()


# ---------- the posting paths: a computed tax whose rate row is gone ----------

def test_sales_posting_path_offers_sale_and_both_taxes(books):
    eng, _ = books
    with eng.connect() as conn:
        with pytest.raises(Refusal) as e:
            sales_service._tax_accounts(company_ctx(conn), [{"tax_id": "missing", "name": "Nope"}])
    assert e.value.code == "tax_unknown"
    assert e.value.message == "I can't find a tax called 'Nope'."
    assert e.value.options == SALE_CHOICES
    assert e.value.data == {"field": "tax", "choices": [{"label": n, "ref": n} for n in SALE_CHOICES]}


def test_bill_posting_path_offers_purchase_and_both_taxes(books):
    eng, _ = books
    with eng.connect() as conn:
        with pytest.raises(Refusal) as e:
            bill_tax.input_tax_lines(company_ctx(conn), [("missing", "Nope", Decimal("1.00"))])
    assert e.value.code == "tax_unknown"
    assert e.value.options == PURCHASE_CHOICES
    assert e.value.data == {"field": "tax", "choices": [{"label": n, "ref": n} for n in PURCHASE_CHOICES]}

