"""A line its document can undo is not recategorized.

recategorize_transaction moved a bank/sales/cost/tax
line of a document with its own undo. The document's undo mirrors the
original posting and does not know the journal, so the undo takes the amount
off the old account while the journal keeps it on the new one. Example:
payment 500 into 1010, recategorized to 1020, then reversed: 1010 -500 and
1020 +500 instead of both 0.

Fix: recategorize refuses a non-control line of such a document with
document_has_undo; the owner undoes the document and records it again.
Supplier, tax and stock kinds refuse always; sales payment and invoice refuse
only real home documents (direct postings keep the default-line card and
foreign lines keep the foreign-row mirror). Journal lines stay movable; control lines
still refuse control_account first.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door, ledger
from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        db.mark_demo(eng, db.EVAL_MARK)
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            accounts.create_account(ctx, number="6020", name="Travel", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="6030", name="Office Supplies", root="expense",
                                    parent="6000", account_type=None)
            masters.create_party(ctx, "customer", "Hooli")
            masters.create_party(ctx, "supplier", "Copperline Metals")
        assert door.books_marked(eng) is True
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, day, voucher_type, voucher_id, spec):
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = []
        for number, debit, credit, who in spec:
            acc = ledger.account_by_number(ctx, number)
            party_id = None
            if who is not None:
                kind = "customer" if acc["account_type"] == "receivable" else "supplier"
                party_id = ctx.conn.execute(select(m.party.c.id).where(
                    m.party.c.company_id == ctx.company_id, m.party.c.kind == kind,
                    m.party.c.name == who)).scalar_one()
            lines.append(ledger.Line(acc["id"], debit=Decimal(debit), credit=Decimal(credit),
                                     party_id=party_id))
        return ledger.post(ctx, date.fromisoformat(day), voucher_type, voucher_id, lines).seq


PROTECTED = [
    ("supplier_payment", "SPAY-2026-00011", "a supplier payment", "reverse the payment"),
    ("tax_payment", "TAX-2026-00011", "a tax payment", "reverse the tax payment"),
    ("stock_goods_received", "GR-2026-00011", "a goods receipt", "reverse the goods receipt"),
    ("stock_opening", "STO-2026-00011", "a stock movement", "cancel the stock movement"),
    ("stock_count", "STC-2026-00011", "a stock movement", "cancel the stock movement"),
    ("stock_write_off", "STW-2026-00011", "a stock movement", "cancel the stock movement"),
]


@pytest.mark.parametrize("voucher_type,voucher,label,undo", PROTECTED)
def test_protected_document_line_refuses_with_undo_text(books, voucher_type, voucher, label, undo):
    post(books, "2026-01-09", voucher_type, voucher,
         [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])
    out = door.act(books, "recategorize_transaction",
                   {"voucher": voucher, "line": 1, "account": "6030"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == f"{voucher} is {label}; to fix it, {undo} and record it again.", out


def test_journal_line_stays_movable(books):
    post(books, "2026-01-09", "journal", "JE-2026-00004",
         [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "JE-2026-00004", "line": 1, "account": "6030"},
                    door.person(books))
    assert card["kind"] == "card", card


def test_control_line_of_protected_document_still_refuses_control_account(books):
    post(books, "2026-01-10", "supplier_payment", "SPAY-2026-00001",
         [("2100", "100.00", "0.00", "Copperline Metals"), ("1100", "0.00", "100.00", None)])
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "SPAY-2026-00001", "line": 1, "account": "6030"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "control_account", out


@pytest.fixture
def sales_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Sales Protect Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": "Hooli"}),
                               ("add_item", {"name": "Checkup", "price": "50.00"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            accounts.create_account(company_ctx(conn), number="4200", name="Consulting",
                                    root="income", parent="4000", account_type=None)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _make_home_invoice(eng, owner):
    card = door.act(eng, "create_invoice", {
        "customer": "Hooli",
        "items": [{"item": "Checkup", "quantity": "1", "rate": "45.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_real_home_invoice_sales_line_refuses(sales_books):
    eng, owner = sales_books
    posted = _make_home_invoice(eng, owner)
    seq = str(posted["ledger"][0]["seq"])
    out = door.act(eng, "recategorize_transaction",
                   {"voucher": seq, "line": 2, "account": "4200"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == f"{seq} is an invoice; to fix it, cancel the invoice and record it again.", out


def test_real_home_payment_bank_line_refuses(sales_books):
    eng, owner = sales_books
    posted = _make_home_invoice(eng, owner)
    number = posted["data"]["number"]
    card = door.act(eng, "record_payment", {
        "customer": "Hooli", "amount": "45.00", "invoice": number}, owner)
    assert card["kind"] == "card", card
    paid = door.approve(eng, card["card_id"], card["digest"], owner)
    assert paid["kind"] == "posted", paid
    seq = str(paid["ledger"][0]["seq"])
    out = door.act(eng, "recategorize_transaction",
                   {"voucher": seq, "account": "4200"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "document_has_undo", out
    assert out["text"] == f"{seq} is a payment; to fix it, reverse the payment and record it again.", out
