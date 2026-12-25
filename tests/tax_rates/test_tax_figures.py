"""Tax figures say what they are and add up.

A cancelled invoice, and a cancelled bill, leave the tax report as if they never were from the
reversal's date on, and stay counted before it. A 0% tax posts no ledger line, and the invoice document
still shows it at 0%. The report converts per voucher and tax, as the posting
does, so 3 lines of 1.05 EUR tax at 1.1 give 3.47 USD in both. Fresh made-up books, through the door.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.db import metadata as _metadata
from erpclaw_purchases import tables as pt
from erpclaw_sales import tables as t
from erpclaw_tax.report import owed_by_tax

TODAY = "2026-11-15"
OCTOBER = {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}
NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
SUPPLIER = "City Power"


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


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
              {"name": "Tax Figures Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        for action, fields in (("add_customer", {"name": "Bright Dental"}),
                               ("add_supplier", {"name": SUPPLIER}),
                               ("add_item", {"name": "Cleaning", "price": "100.00", "kind": "service"}),
                               ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}),
                               ("add_tax_rate", {"name": "VAT21", "kind": "sale", "rate": "21"}),
                               ("add_tax_rate", {"name": "EXEMPT0", "kind": "sale", "rate": "0"}),
                               ("add_tax_rate", {"name": "INPUT6", "kind": "purchase", "rate": "6"}),
                               ("add_tax_rate", {"name": "INPUT0", "kind": "purchase", "rate": "0"})):
            _play(eng, owner, action, fields, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _owed(eng, owner, period):
    out = door.act(eng, "get_metric", {"metric": "tax_owed", "period": dict(period)}, owner)
    assert out["kind"] == "read", out
    return out


def _row(out, name):
    return next(r["value"] for r in out["data"]["rows"] if r["name"] == name)


def _lifetime(eng):
    with eng.connect() as conn:
        return {p.name: p for p in owed_by_tax(company_ctx(conn))}


def _posted_lines(eng, voucher_type, voucher_id):
    """A voucher's ledger lines as (account number, debit, credit, functional debit, functional credit)."""
    with eng.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == voucher_type,
            m.posting.c.voucher_id == voucher_id)).mappings().one()
        rows = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings().all()
    return [(r["number"], r["debit"], r["credit"], r["functional_debit"], r["functional_credit"]) for r in rows]


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def _account(eng, tax):
    """The liability account number of a tax, as the rate table names it."""
    rate = _metadata.tables["tax_rate"]
    with eng.connect() as conn:
        account_id = conn.execute(select(rate.c.liability_account_id).where(
            rate.c.name == tax).limit(1)).scalar_one()
        return conn.execute(select(m.account.c.number).where(m.account.c.id == account_id)).scalar_one()


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(pt.purchase_bill).where(
            pt.purchase_bill.c.number == number)).mappings().one())


# ---------- A cancel leaves the report as if the document never was, from its date on

def test_a_cancelled_invoice_leaves_the_tax_report_from_the_reversal_date(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "5", "taxes": ["VAT"]}]},
        monkeypatch, "2026-10-20")
    number = posted["data"]["number"]
    assert _row(_owed(eng, owner, OCTOBER), "VAT") == "100.00"
    _play(eng, owner, "cancel_invoice", {"invoice": number}, monkeypatch)
    assert _invoice(eng, number)["status"] == "cancelled"
    october = _owed(eng, owner, OCTOBER)
    assert _row(october, "VAT") == "100.00", october  # before the reversal it stood
    november = _owed(eng, owner, NOVEMBER)
    assert _row(november, "VAT") == "0.00", november  # the metric is the balance at the end: nothing is owed
    assert "collected -100.00 on base -500.00" in november["text"], november["text"]
    life = _lifetime(eng)["VAT"]
    assert (life.collected, life.base, life.owed) == (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))


def test_a_cancelled_bill_takes_its_input_tax_out_of_tax_owed_from_the_reversal_date(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT6"]}],
        "date": "2026-10-20", "due_date": "2026-11-20"}, monkeypatch)
    number = posted["data"]["number"]
    assert _row(_owed(eng, owner, OCTOBER), "INPUT6") == "-15.00"
    assert _lifetime(eng)["INPUT6"].on_bills == Decimal("15.00")
    _play(eng, owner, "cancel_bill", {"bill": number}, monkeypatch)
    assert _bill(eng, number)["status"] == "cancelled"
    assert _row(_owed(eng, owner, OCTOBER), "INPUT6") == "-15.00"  # before the reversal it stood
    assert _row(_owed(eng, owner, NOVEMBER), "INPUT6") == "0.00"  # the balance at the end of November
    life = _lifetime(eng)["INPUT6"]
    assert (life.on_bills, life.owed) == (Decimal("0.00"), Decimal("0.00"))


# ---------- a 0% tax posts no ledger line, and the document still shows it

def test_a_zero_percent_tax_on_an_invoice_posts_no_line_and_the_document_shows_it(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental",
        "items": [{"item": "Cleaning", "quantity": "1", "taxes": ["EXEMPT0"]},
                  {"item": "Cleaning", "quantity": "2", "taxes": ["VAT"]}]}, monkeypatch)
    inv = _invoice(eng, posted["data"]["number"])
    assert inv["total"] == Decimal("340.00")
    lines = _posted_lines(eng, "sales_invoice", inv["id"])
    assert sorted((n, d, c) for n, d, c, _, _ in lines) == sorted([
        ("1200", Decimal("340.00"), Decimal("0.00")), ("4100", Decimal("0.00"), Decimal("300.00")),
        (_account(eng, "VAT"), Decimal("0.00"), Decimal("40.00"))]), lines
    # the card's books are the posting: no 0.00 entry the ledger does not hold
    assert sorted(b["amount"] for b in card["books"]) == ["300.00", "340.00", "40.00"], card["books"]
    doc = door.act(eng, "get_invoice_document", {"invoice": inv["number"]}, owner)
    assert doc["kind"] == "read", doc
    assert "Tax EXEMPT0 on 100.00 = 0.00." in doc["text"], doc["text"]
    assert "Tax VAT on 200.00 = 40.00." in doc["text"], doc["text"]
    assert "Total 340.00." in doc["text"], doc["text"]
    assert _row(_owed(eng, owner, NOVEMBER), "EXEMPT0") == "0.00"
    assert "collected 0.00 on base 100.00" in _owed(eng, owner, NOVEMBER)["text"]


def test_a_zero_percent_tax_alone_on_a_draft_submits(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "submit": False,
        "items": [{"item": "Cleaning", "quantity": "1", "taxes": ["EXEMPT0"]}]}, monkeypatch)
    number = posted["data"]["number"]
    card, _ = _play(eng, owner, "submit_invoice", {"invoice": number}, monkeypatch)
    inv = _invoice(eng, number)
    assert inv["status"] == "submitted"
    assert sorted((n, d, c) for n, d, c, _, _ in _posted_lines(eng, "sales_invoice", inv["id"])) == [
        ("1200", Decimal("100.00"), Decimal("0.00")), ("4100", Decimal("0.00"), Decimal("100.00"))]
    assert sorted(b["amount"] for b in card["books"]) == ["100.00", "100.00"], card["books"]
    doc = door.act(eng, "get_invoice_document", {"invoice": number}, owner)
    assert "Tax EXEMPT0 on 100.00 = 0.00." in doc["text"], doc["text"]


def test_a_zero_percent_tax_on_a_bill_posts_no_line(books, monkeypatch):
    eng, owner = books
    card, posted = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10",
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT0"]},
                  {"account": "Electricity", "amount": "100.00", "taxes": ["INPUT6"]}]}, monkeypatch)
    bill = _bill(eng, posted["data"]["number"])
    assert bill["total"] == Decimal("356.00")
    lines = _posted_lines(eng, "supplier_bill", bill["id"])
    assert sorted((n, d, c) for n, d, c, _, _ in lines) == sorted([
        ("6200", Decimal("250.00"), Decimal("0.00")), ("6200", Decimal("100.00"), Decimal("0.00")),
        (_account(eng, "INPUT6"), Decimal("6.00"), Decimal("0.00")),
        ("2100", Decimal("0.00"), Decimal("356.00"))]), lines
    assert sorted(b["amount"] for b in card["books"]) == ["100.00", "250.00", "356.00", "6.00"], card["books"]


def test_a_zero_percent_tax_on_a_foreign_bill_posts_no_line(books, monkeypatch):
    eng, owner = books
    _, posted = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10", "currency": "EUR",
        "rate": "1.1",
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT0"]},
                  {"account": "Electricity", "amount": "100.00", "taxes": ["INPUT6"]}]}, monkeypatch)
    bill = _bill(eng, posted["data"]["number"])
    lines = _posted_lines(eng, "supplier_bill", bill["id"])
    account = _account(eng, "INPUT6")
    tax = [ln for ln in lines if ln[0] == account]
    assert tax == [(account, Decimal("6.00"), Decimal("0.00"), Decimal("6.60"), Decimal("0.00"))], lines
    assert sum(ln[3] for ln in lines) == sum(ln[4] for ln in lines)


# ---------- the report agrees with the ledger to the cent

def test_the_report_converts_per_voucher_and_tax_as_the_posting_does(books, monkeypatch):
    """3 lines of 1.05 EUR tax at 1.1: the ledger holds 3.47 USD (3.15 x 1.1 = 3.465), and so does the report
    (not 3 x 1.16 = 3.48)."""
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "currency": "EUR", "rate": "1.1",
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "5.00", "taxes": ["VAT21"]}
                  for _ in range(3)]}, monkeypatch)
    inv = _invoice(eng, posted["data"]["number"])
    account = _account(eng, "VAT21")
    liability = [ln for ln in _posted_lines(eng, "sales_invoice", inv["id"]) if ln[0] == account]
    assert liability == [(account, Decimal("0.00"), Decimal("3.15"), Decimal("0.00"), Decimal("3.47"))], liability
    out = _owed(eng, owner, NOVEMBER)
    assert _row(out, "VAT21") == "3.47", out
    assert "collected 3.47 on base 16.50" in out["text"], out["text"]
