"""Taxes included in a price share one base on every way in: a bill posted at once, a draft bill submitted
later, a credit note on an invoice, and a line with a fixed and a percent tax both included. Fresh made-up
books, through the door."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_purchases import tables as pt
from erpclaw_sales import tables as st

TODAY = "2026-11-15"
CUSTOMER = "Bright Dental"
SUPPLIER = "City Power"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "Shared Base Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_customer", {"name": CUSTOMER})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        _play(eng, owner, "add_item", {"name": "Cleaning", "price": "90.00"})
        for name, kind, rate in (("GST10", "sale", "10"), ("PST5", "sale", "5"),
                                 ("INGST10", "purchase", "10"), ("INPST5", "purchase", "5"),
                                 ("VAT20", "sale", "20")):
            _play(eng, owner, "add_tax_rate", {"name": name, "kind": kind, "rate": rate, "price_included": True})
        _play(eng, owner, "add_tax_rate", {"name": "ECO", "kind": "sale", "fixed": "5.00", "price_included": True})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _posting(eng, voucher_type, voucher_id):
    """The posting's lines as (account name, debit, credit), in line order."""
    with eng.connect() as conn:
        posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == voucher_type, m.posting.c.voucher_id == voucher_id)).scalar_one()
        rows = conn.execute(select(m.account.c.name, m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting).order_by(m.ledger_entry.c.line_no)).all()
    return sorted((name, debit, credit) for name, debit, credit in rows)


def _stored(eng, voucher_type, voucher_id):
    """The stored tax rows: (tax, kind, base, amount), sorted."""
    from erpclaw_core.db import metadata

    line, rate = metadata.tables["tax_line"], metadata.tables["tax_rate"]
    with eng.connect() as conn:
        rows = conn.execute(select(rate.c.name, line.c.kind, line.c.base, line.c.amount).join(
            rate, rate.c.id == line.c.tax_rate_id).where(
            line.c.voucher_type == voucher_type, line.c.voucher_id == voucher_id)).all()
    return sorted((name, kind, base, amount) for name, kind, base, amount in rows)


def _bill_id(eng, number):
    with eng.connect() as conn:
        return conn.execute(select(pt.purchase_bill.c.id).where(pt.purchase_bill.c.number == number)).scalar_one()


BILL_POSTING = [
    ("Accounts Payable", Decimal("0.00"), Decimal("115.00")),
    ("Electricity", Decimal("100.00"), Decimal("0.00")),
    ("Tax payable — INGST10", Decimal("10.00"), Decimal("0.00")),
    ("Tax payable — INPST5", Decimal("5.00"), Decimal("0.00"))]

BILL_ROWS = [
    ("INGST10", "base", Decimal("100.00"), Decimal("100.00")),
    ("INGST10", "tax", Decimal("100.00"), Decimal("10.00")),
    ("INPST5", "base", Decimal("100.00"), Decimal("100.00")),
    ("INPST5", "tax", Decimal("100.00"), Decimal("5.00"))]


def test_a_bill_with_two_included_taxes_debits_the_shared_base(books):
    eng, owner = books
    _, posted = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10",
        "lines": [{"account": "Electricity", "amount": "115.00", "taxes": ["INGST10", "INPST5"]}]})
    bill_id = _bill_id(eng, posted["data"]["number"])
    assert _posting(eng, "supplier_bill", bill_id) == BILL_POSTING
    assert _stored(eng, "supplier_bill", bill_id) == BILL_ROWS


def test_a_draft_bill_with_two_included_taxes_submits_at_the_shared_base(books):
    eng, owner = books
    _, posted = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10", "submit": False,
        "lines": [{"account": "Electricity", "amount": "115.00", "taxes": ["INPST5", "INGST10"]}]})
    number = posted["data"]["number"]
    _play(eng, owner, "submit_bill", {"bill": number})
    bill_id = _bill_id(eng, number)
    assert _posting(eng, "supplier_bill", bill_id) == BILL_POSTING
    assert _stored(eng, "supplier_bill", bill_id) == BILL_ROWS


def test_a_credit_note_gives_back_both_taxes_on_the_shared_base(books):
    """The credit note takes its tax from the invoice's stored rows: each tax on the shared base."""
    eng, owner = books
    _, posted = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "2", "rate": "115.00", "taxes": ["GST10", "PST5"]}]})
    with eng.connect() as conn:
        inv_id = conn.execute(select(st.invoice.c.id).where(
            st.invoice.c.number == posted["data"]["number"])).scalar_one()
    assert _stored(eng, "sales_invoice", inv_id) == [
        ("GST10", "base", Decimal("200.00"), Decimal("200.00")),
        ("GST10", "tax", Decimal("200.00"), Decimal("20.00")),
        ("PST5", "base", Decimal("200.00"), Decimal("200.00")),
        ("PST5", "tax", Decimal("200.00"), Decimal("10.00"))]
    card, credited = _play(eng, owner, "create_credit_note", {
        "invoice": posted["data"]["number"], "items": [{"item": "Cleaning", "quantity": "1"}]})
    assert [row["value"] for row in card["rows"] if row["label"] == "Tax"] == [
        "GST10 on 100.00 = 10.00", "PST5 on 100.00 = 5.00"]
    with eng.connect() as conn:
        credit_id = conn.execute(select(st.credit_note.c.id).where(
            st.credit_note.c.number == credited["data"]["number"])).scalar_one()
    taxes = [line for line in _posting(eng, "sales_credit_note", credit_id) if line[0].startswith("Tax payable")]
    assert taxes == [("Tax payable — GST10", Decimal("10.00"), Decimal("0.00")),
                     ("Tax payable — PST5", Decimal("5.00"), Decimal("0.00"))]


def test_a_fixed_and_a_percent_tax_included_share_one_base(books):
    """125.00 with ECO 5.00 and VAT20 both included: base = (125.00 - 5.00) / 1.20 = 100.00."""
    eng, owner = books
    card, posted = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Cleaning", "quantity": "1", "rate": "125.00", "taxes": ["VAT20", "ECO"]}]})
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Untaxed"] == "100.00 USD"
    assert rows["Total"] == "125.00 USD"
    with eng.connect() as conn:
        inv_id = conn.execute(select(st.invoice.c.id).where(
            st.invoice.c.number == posted["data"]["number"])).scalar_one()
    assert _stored(eng, "sales_invoice", inv_id) == [
        ("ECO", "base", Decimal("100.00"), Decimal("100.00")),
        ("ECO", "tax", Decimal("100.00"), Decimal("5.00")),
        ("VAT20", "base", Decimal("100.00"), Decimal("100.00")),
        ("VAT20", "tax", Decimal("100.00"), Decimal("20.00"))]
    assert ("Sales", Decimal("0.00"), Decimal("100.00")) in _posting(eng, "sales_invoice", inv_id)
