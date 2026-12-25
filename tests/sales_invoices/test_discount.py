"""A discount at billing time or after, through the door on fresh made-up books.

At creation, `create_invoice` takes a percent or a fixed discount and posts the
reduced total as income. After submit, `apply_invoice_discount` posts the
discount to 4120 Discounts Given against the receivable, cutting the
outstanding; the invoice's own lines and postings are never touched.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_sales import tables as t

from conftest import drop_everything, empty_books


def _play(eng, owner, action, fields, monkeypatch, day="2026-11-15"):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    refused = door.act(eng, action, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Harbor Dental Supply in USD, Bright
    Dental, Cleaning at 90.00 and Filling at 100.00 (services). Today is
    2026-11-15."""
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
        for name, price in (("Cleaning", "90.00"), ("Filling", "100.00")):
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "service"},
                  monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _posting_lines(eng, voucher_type, voucher_id):
    """(account number, side, amount, party name) of a posting, in line order."""
    le, p, a, party = m.ledger_entry, m.posting, m.account, m.party
    with eng.connect() as conn:
        rows = conn.execute(select(a.c.number, le.c.debit, le.c.credit, party.c.name)
                            .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                            .outerjoin(party, party.c.id == le.c.party_id)
                            .where(p.c.voucher_type == voucher_type, p.c.voucher_id == voucher_id)
                            .order_by(le.c.line_no)).all()
    return [(r.number, "debit" if r.debit else "credit", r.debit or r.credit, r.name) for r in rows]


def _invoice_lines(eng, inv_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.invoice_line).where(
            t.invoice_line.c.invoice_id == inv_id).order_by(t.invoice_line.c.line_no)).mappings()]


# --- 1. the worked example at creation ---------------------------------------------------------------

def test_percent_discount_at_creation_posts_the_reduced_total(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "create_invoice",
                         {"customer": "Bright Dental",
                          "items": [{"item": "Cleaning", "quantity": "3"}],
                          "discount_percent": 10},
                         monkeypatch)
    figures = _rows(card)
    assert figures["Net"] == ["270.00"], figures
    assert figures["Discount"] == ["27.00"], figures
    assert figures["Total"] == ["243.00"], figures
    assert posted["data"] == {"number": posted["data"]["number"], "total": "243.00"}
    inv = _invoice(eng, posted["data"]["number"])
    assert (inv["total"], inv["outstanding"], inv["status"]) == (Decimal("243.00"), Decimal("243.00"), "submitted")
    assert (inv["discount_percent"], inv["discount_amount"]) == (Decimal("10"), Decimal("27.00"))
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", Decimal("243.00"), "Bright Dental"),
        ("4100", "credit", Decimal("243.00"), None)]


# --- 2. a fixed discount at creation -----------------------------------------------------------------

def test_fixed_discount_at_creation_posts_the_reduced_total(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "create_invoice",
                         {"customer": "Bright Dental",
                          "items": [{"item": "Cleaning", "quantity": "3"}],
                          "discount_amount": "25.00"},
                         monkeypatch)
    figures = _rows(card)
    assert figures["Net"] == ["270.00"], figures
    assert figures["Discount"] == ["25.00"], figures
    assert figures["Total"] == ["245.00"], figures
    inv = _invoice(eng, posted["data"]["number"])
    assert (inv["total"], inv["discount_percent"], inv["discount_amount"]) == (
        Decimal("245.00"), None, Decimal("25.00"))
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", Decimal("245.00"), "Bright Dental"),
        ("4100", "credit", Decimal("245.00"), None)]


# --- 3. creation refusals ----------------------------------------------------------------------------

def _creation(args):
    return {"customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "3"}], **args}


def test_percent_and_amount_together_are_refused(books):
    eng, owner = books
    refused = _refuse(eng, owner, "create_invoice",
                      _creation({"discount_percent": 10, "discount_amount": "25.00"}))
    assert refused["code"] == "discount_both"


def test_zero_and_hundred_percent_at_creation_are_refused(books):
    eng, owner = books
    for percent in (0, 100, 150):
        refused = _refuse(eng, owner, "create_invoice", _creation({"discount_percent": percent}))
        assert refused["code"] == "discount_bad_percent", percent


def test_amount_at_or_above_net_at_creation_is_refused(books):
    eng, owner = books
    for amount in ("270.00", "300.00"):
        refused = _refuse(eng, owner, "create_invoice", _creation({"discount_amount": amount}))
        assert refused["code"] == "discount_exceeds_total", amount


# --- 4. after submit ---------------------------------------------------------------------------------

def test_fixed_discount_after_submit_cuts_the_outstanding(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    card, posted = _play(eng, owner, "apply_invoice_discount",
                         {"invoice": number, "amount": "50.00"},
                         monkeypatch)
    assert card["title"] == "Grant an invoice discount"
    figures = _rows(card)
    assert figures["Owed before the discount"] == ["500.00"], figures
    assert "Net" not in figures, figures
    assert figures["Discount"] == ["50.00"], figures
    assert figures["New outstanding"] == ["450.00"], figures
    assert [b["text"] for b in card["books"]] == [
        "Discounts Given +50.00", "Accounts Receivable (Bright Dental) -50.00"]
    assert posted["data"] == {"number": number, "discount": "50.00", "outstanding": "450.00"}
    assert [(a["what"], a["value"]) for a in posted["amounts"]] == [
        ("amount", "50.00"), ("outstanding", "450.00")]
    assert posted["ledger"][0]["voucher_type"] == "sales_discount"
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in posted["ledger"][0]["lines"]] == [
        ("4120", "debit", "50.00", None), ("1200", "credit", "50.00", "Bright Dental")]
    inv = _invoice(eng, number)
    assert (inv["outstanding"], inv["status"]) == (Decimal("450.00"), "partly_paid")
    with eng.connect() as conn:
        rows = conn.execute(select(t.discount).where(t.discount.c.invoice_id == inv["id"])).mappings().all()
    assert [(r["amount"], r["currency"]) for r in rows] == [(Decimal("50.00"), "USD")]
    assert _posting_lines(eng, "sales_discount", rows[0]["id"]) == [
        ("4120", "debit", Decimal("50.00"), None),
        ("1200", "credit", Decimal("50.00"), "Bright Dental")]


def test_percent_discount_after_submit_and_full_discount_pays(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    card, posted = _play(eng, owner, "apply_invoice_discount",
                         {"invoice": number, "percent": 10},
                         monkeypatch)
    assert _rows(card)["New outstanding"] == ["450.00"]
    assert posted["data"] == {"number": number, "discount": "50.00", "outstanding": "450.00"}
    _, paid = _play(eng, owner, "apply_invoice_discount",
                    {"invoice": number, "percent": 100},
                    monkeypatch)
    assert paid["data"] == {"number": number, "discount": "450.00", "outstanding": "0.00"}
    assert _invoice(eng, number)["status"] == "paid"


# --- 5. after-submit refusals --------------------------------------------------------------------------

def test_discount_above_the_outstanding_is_refused(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    refused = _refuse(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "500.01"})
    assert refused["code"] == "discount_exceeds_outstanding"
    assert "500.00" in refused["text"], refused["text"]  # names the outstanding


def test_discount_on_a_paid_invoice_is_refused(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    _play(eng, owner, "record_payment",
          {"customer": "Bright Dental", "amount": "500.00", "invoice": number},
          monkeypatch)
    assert _invoice(eng, number)["status"] == "paid"
    refused = _refuse(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "10.00"})
    assert refused["code"] == "invoice_not_open"


def test_after_submit_needs_exactly_one_of_percent_or_amount(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    refused = _refuse(eng, owner, "apply_invoice_discount",
                      {"invoice": number, "percent": 10, "amount": "10.00"})
    assert refused["code"] == "discount_both"
    refused = _refuse(eng, owner, "apply_invoice_discount", {"invoice": number})
    assert refused["code"] == "discount_missing"
    refused = _refuse(eng, owner, "apply_invoice_discount", {"invoice": number, "percent": 0})
    assert refused["code"] == "discount_bad_percent"
    refused = _refuse(eng, owner, "apply_invoice_discount", {"invoice": "INV-2026-99999", "amount": "10.00"})
    assert refused["code"] == "invoice_unknown"


# --- 6. the invoice's own postings never move ----------------------------------------------------------

def test_after_submit_leaves_the_invoice_lines_in_the_books_unchanged(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    inv = _invoice(eng, invoice["data"]["number"])
    before_posting = _posting_lines(eng, "sales_invoice", inv["id"])
    before_lines = _invoice_lines(eng, inv["id"])
    _play(eng, owner, "apply_invoice_discount",
          {"invoice": inv["number"], "amount": "50.00", "reason": "Goodwill"},
          monkeypatch)
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == before_posting
    assert _invoice_lines(eng, inv["id"]) == before_lines


# --- the paths around the discount ---------------------------------------------------------------------

def test_discount_on_a_draft_submits_with_net_and_total(books, monkeypatch):
    eng, owner = books
    _, draft = _play(eng, owner, "create_invoice",
                     {"customer": "Bright Dental",
                      "items": [{"item": "Cleaning", "quantity": "3"}],
                      "discount_percent": 10, "submit": False},
                     monkeypatch)
    number = draft["data"]["number"]
    inv = _invoice(eng, number)
    assert (inv["status"], inv["total"], inv["discount_amount"]) == (
        "draft", Decimal("243.00"), Decimal("27.00"))
    card = door.act(eng, "submit_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    figures = _rows(card)
    assert (figures["Net"], figures["Discount"], figures["Total"]) == (["270.00"], ["27.00"], ["243.00"])
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    inv = _invoice(eng, number)
    assert (inv["status"], inv["outstanding"]) == ("submitted", Decimal("243.00"))


def test_a_discounted_invoice_cannot_be_cancelled(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "50.00"}, monkeypatch)
    refused = _refuse(eng, owner, "cancel_invoice", {"invoice": number})
    assert refused["code"] == "has_discounts"


def test_payment_after_a_discount_says_paid(books, monkeypatch):
    eng, owner = books
    _, invoice = _play(eng, owner, "create_invoice",
                       {"customer": "Bright Dental",
                        "items": [{"item": "Filling", "quantity": "5"}]},
                       monkeypatch)
    number = invoice["data"]["number"]
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "50.00"}, monkeypatch)
    _, paid = _play(eng, owner, "record_payment",
                    {"customer": "Bright Dental", "amount": "450.00", "invoice": number},
                    monkeypatch)
    assert f"{number} 450.00 USD (now paid)" in paid["text"], paid["text"]
    assert _invoice(eng, number)["status"] == "paid"
