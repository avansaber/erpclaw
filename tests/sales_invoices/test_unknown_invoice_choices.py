"""An unknown invoice number comes back with choices, through the door.

A short number that fits two invoices, a number that fits none, and a book
with no invoices each refuse `invoice_unknown`. The choices name the fitting
invoices, or the ten newest by date then number, each labelled with its
number, customer and total. An exact number and a short number that fits one
invoice answer as before.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import read_only


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@pytest.fixture
def books(monkeypatch):
    """Harbor Dental Supply in USD, Bright Dental, Filling at 100.00 (a service)."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Harbor Dental Supply", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": "Bright Dental"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item",
              {"name": "Filling", "price": "100.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch, day):
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Bright Dental",
                       "items": [{"item": "Filling", "quantity": "1"}]},
                      monkeypatch, day)
    return posted["data"]["number"]


def _two_fitting_thirds(eng, owner, monkeypatch):
    """INV-2025-00003 and INV-2026-00003, three on a day in each year."""
    numbers = [_invoice(eng, owner, monkeypatch, "2025-06-01") for _ in range(3)]
    numbers += [_invoice(eng, owner, monkeypatch, "2026-06-01") for _ in range(3)]
    assert numbers == [f"INV-{year}-{i:05d}" for year in (2025, 2026) for i in (1, 2, 3)]
    return numbers


def test_short_number_fitting_two_gives_both(books, monkeypatch):
    eng, owner = books
    _two_fitting_thirds(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "record_payment",
                      {"invoice": "3", "amount": "10.00"}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused
    assert "More than one invoice ends in '3'" in refused["text"], refused
    expected = ["INV-2026-00003", "INV-2025-00003"]
    assert [c["fields"] for c in refused["choices"]] == [{"invoice": n} for n in expected], refused
    for choice, number in zip(refused["choices"], expected):
        assert number in choice["label"], choice
        assert "Bright Dental" in choice["label"], choice
        assert "100.00" in choice["label"], choice
    # A choice sent back is accepted under the same field.
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    card = door.act(eng, "record_payment",
                    {**refused["choices"][0]["fields"], "amount": "10.00"}, owner)
    assert card["kind"] == "card", card


def test_no_fit_gives_the_ten_newest(books, monkeypatch):
    eng, owner = books
    numbers = [_invoice(eng, owner, monkeypatch, f"2026-01-{day:02d}") for day in range(1, 13)]
    assert numbers == [f"INV-2026-{i:05d}" for i in range(1, 13)]
    refused = _refuse(eng, owner, "record_payment",
                      {"invoice": "INV-9999", "amount": "10.00"}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused
    expected = [f"INV-2026-{i:05d}" for i in range(12, 2, -1)]
    assert [c["fields"] for c in refused["choices"]] == [{"invoice": n} for n in expected], refused


def test_no_invoices_gives_no_choices(books, monkeypatch):
    eng, owner = books
    refused = _refuse(eng, owner, "record_payment",
                      {"invoice": "INV-9999", "amount": "10.00"}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused
    assert refused["choices"] == [], refused
    assert "can't find invoice" in refused["text"], refused
    assert "books have no invoices" in refused["text"], refused


def test_document_lists_invoices_and_credit_notes(books, monkeypatch):
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "2026-02-01")
    second = _invoice(eng, owner, monkeypatch, "2026-02-01")
    _, credit = _play(eng, owner, "create_credit_note",
                      {"invoice": first, "everything": True}, monkeypatch, "2026-02-10")
    credit_number = credit["data"]["number"]
    refused = _refuse(eng, owner, "get_invoice_document",
                      {"invoice": "INV-9999"}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused
    assert "can't find invoice" in refused["text"], refused
    expected = [credit_number, second, first]
    assert [c["fields"] for c in refused["choices"]] == [{"invoice": n} for n in expected], refused
    credit_choice, invoice_choice = refused["choices"][0], refused["choices"][1]
    assert "Credit note" in credit_choice["label"], credit_choice
    assert credit_number in credit_choice["label"], credit_choice
    assert "Bright Dental" in credit_choice["label"], credit_choice
    assert "100.00" in credit_choice["label"], credit_choice
    assert "Invoice" in invoice_choice["label"], invoice_choice
    assert second in invoice_choice["label"], invoice_choice
    assert "Bright Dental" in invoice_choice["label"], invoice_choice
    assert "100.00" in invoice_choice["label"], invoice_choice


def test_recurring_choice_names_from_invoice(books, monkeypatch):
    eng, owner = books
    _two_fitting_thirds(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "create_recurring_invoice",
                      {"from_invoice": "3", "unit": "month"}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused
    expected = ["INV-2026-00003", "INV-2025-00003"]
    assert [c["fields"] for c in refused["choices"]] == [
        {"from_invoice": n} for n in expected], refused
    # A choice sent back is accepted under that field, not refused for its name.
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    card = door.act(eng, "create_recurring_invoice",
                    {**refused["choices"][0]["fields"], "unit": "month"}, owner)
    assert card["kind"] == "card", card


def test_exact_and_unique_short_numbers_answer_as_today(books, monkeypatch):
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "2026-03-01")
    second = _invoice(eng, owner, monkeypatch, "2026-03-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    card = door.act(eng, "record_payment", {"invoice": first, "amount": "10.00"}, owner)
    assert card["kind"] == "card", card
    card = door.act(eng, "record_payment", {"invoice": "2", "amount": "10.00"}, owner)
    assert card["kind"] == "card", card
    out = door.act(eng, "get_invoice_document", {"invoice": second}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["number"] == second, out


def test_document_model_falls_back_and_refuses_with_choices(books, monkeypatch):
    eng, owner = books
    first = _invoice(eng, owner, monkeypatch, "2026-02-01")
    second = _invoice(eng, owner, monkeypatch, "2026-02-01")
    import erpclaw_sales_documents.documents as documents

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    with read_only(eng) as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as raised:
            documents.get_document_model(ctx, "INV-9999")
    refusal = raised.value
    assert refusal.code == "invoice_unknown", refusal.message
    assert "can't find invoice" in refusal.message, refusal.message
    assert refusal.options == [second, first], refusal.options
    labels = [c["label"] for c in refusal.data["choices"]]
    assert any(second in label for label in labels), labels
    assert any(first in label for label in labels), labels


def test_send_due_reminders_unknown_invoice_names_it_without_choices(books, monkeypatch):
    eng, owner = books
    _invoice(eng, owner, monkeypatch, "2026-02-01")
    _play(eng, owner, "set_reminder_plan", {"steps": [3]}, monkeypatch)
    refused = _refuse(eng, owner, "send_due_reminders",
                      {"invoices": ["INV-9999"]}, monkeypatch)
    assert refused["code"] == "invoice_unknown", refused
    assert refused["choices"] == [], refused
    assert "INV-9999" in refused["text"], refused
