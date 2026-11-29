"""A draft bill with price-included tax submits, and posts its expense at the line's base.

The review's example: draft bill 106.00 (100.00 base + 6.00 included tax). The submit check added the stored
tax to the line nets (112.00 against 106.00) and refused `lines_differ`, and behind it the submit plan debited
the expense legs with the full line nets. The submit now adds only the added (excluded) taxes, and debits each
expense leg with its base, as the create path does (line base = net less the line's included taxes).
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
SUPPLIER = "City Power"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "Included Bill Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        _play(eng, owner, "add_tax_rate", {"name": "INCL6", "kind": "purchase", "rate": "6",
                                           "price_included": True})
        _play(eng, owner, "add_tax_rate", {"name": "ADD10", "kind": "purchase", "rate": "10"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _lines(eng, bill_id):
    with eng.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "supplier_bill", m.posting.c.voucher_id == bill_id)).mappings().one()
        rows = conn.execute(select(m.ledger_entry, m.account.c.name).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings().all()
    return [(r["name"], r["debit"], r["credit"], r["functional_debit"], r["functional_credit"]) for r in rows]


def _draft(eng, owner, lines, **extra):
    _, posted = _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": "2026-11-10", "due_date": "2026-12-10", "submit": False,
        "lines": lines, **extra})
    return posted["data"]["number"]


def test_a_draft_with_included_tax_submits_at_its_base(books):
    eng, owner = books
    number = _draft(eng, owner, [{"account": "Electricity", "amount": "106.00", "taxes": ["INCL6"]}])
    assert _bill(eng, number)["total"] == Decimal("106.00")
    card, _ = _play(eng, owner, "submit_bill", {"bill": number})
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Electricity (6200) +100.00", "100.00"),
        ("INCL6 +6.00", "6.00"),
        ("Accounts Payable (City Power) +106.00", "106.00")], card["books"]
    bill = _bill(eng, number)
    assert bill["status"] == "submitted"
    assert [(n, d, c) for n, d, c, _, _ in _lines(eng, bill["id"])] == [
        ("Electricity", Decimal("100.00"), Decimal("0.00")),
        ("Tax payable \u2014 INCL6", Decimal("6.00"), Decimal("0.00")),
        ("Accounts Payable", Decimal("0.00"), Decimal("106.00"))]


def test_a_draft_with_included_and_added_tax_submits(books):
    """Line 1 106.00 with 6% included (100.00 + 6.00), line 2 200.00 with 10% added (+ 20.00): total 326.00."""
    eng, owner = books
    number = _draft(eng, owner, [{"account": "Electricity", "amount": "106.00", "taxes": ["INCL6"]},
                                 {"account": "Electricity", "amount": "200.00", "taxes": ["ADD10"]}])
    assert _bill(eng, number)["total"] == Decimal("326.00")
    _play(eng, owner, "submit_bill", {"bill": number})
    bill = _bill(eng, number)
    lines = _lines(eng, bill["id"])
    assert sorted((n, d, c) for n, d, c, _, _ in lines) == sorted([
        ("Electricity", Decimal("100.00"), Decimal("0.00")),
        ("Electricity", Decimal("200.00"), Decimal("0.00")),
        ("Tax payable \u2014 ADD10", Decimal("20.00"), Decimal("0.00")),
        ("Tax payable \u2014 INCL6", Decimal("6.00"), Decimal("0.00")),
        ("Accounts Payable", Decimal("0.00"), Decimal("326.00"))]), lines


def test_a_foreign_draft_with_included_tax_submits_at_its_base(books):
    eng, owner = books
    number = _draft(eng, owner, [{"account": "Electricity", "amount": "106.00", "taxes": ["INCL6"]}],
                    currency="EUR", rate="1.1")
    _play(eng, owner, "submit_bill", {"bill": number})
    bill = _bill(eng, number)
    lines = _lines(eng, bill["id"])
    assert lines == [
        ("Electricity", Decimal("100.00"), Decimal("0.00"), Decimal("110.00"), Decimal("0.00")),
        ("Tax payable \u2014 INCL6", Decimal("6.00"), Decimal("0.00"), Decimal("6.60"), Decimal("0.00")),
        ("Accounts Payable", Decimal("0.00"), Decimal("106.00"), Decimal("0.00"), Decimal("116.60"))], lines
