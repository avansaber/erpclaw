"""cancel_bill and delete_draft_bill give bills an undo.

Through the door: cancel_bill posts the exact mirror of the bill's posting,
closes its open payable, marks it cancelled, refuses a second cancel and
refuses has_payments naming the payment; delete_draft_bill removes a draft
and its lines and refuses a submitted bill naming cancel_bill; the guards
still refuse a raw cancel without the mirror.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as t

TODAY = "2026-11-17"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _record(eng, owner, amount="300.00", submit=True):
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _posting(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        return dict(conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == voucher_type,
            m.posting.c.voucher_id == voucher_id)).mappings().one())


def _entries(eng, posting_id):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting_id).order_by(
            m.ledger_entry.c.line_no)).mappings()]


def _payable(eng, bill_id):
    with eng.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_id == bill_id)).mappings().one())


def test_cancel_bill_posts_exact_mirror_and_closes_payable(books):
    eng, owner = books
    number = _record(eng, owner)
    bill = _bill(eng, number)
    original = _posting(eng, "supplier_bill", bill["id"])
    before = _entries(eng, original["id"])
    assert len(before) == 2
    item = _payable(eng, bill["id"])
    assert item["status"] == "open"
    assert item["outstanding"] == Decimal("300.00")

    card = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert any(f.get("field") == "date" and f.get("value") == TODAY
               for f in card.get("filled_in", [])), card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted

    cancelled = _bill(eng, number)
    assert cancelled["status"] == "cancelled"
    closed = _payable(eng, bill["id"])
    assert closed["status"] == "reversed"
    assert closed["outstanding"] == Decimal("0.00")
    mirror_posting = _posting(eng, "supplier_bill:reversal", bill["id"])
    assert mirror_posting["reverses_posting_id"] == original["id"]
    assert mirror_posting["posting_date"].isoformat() == TODAY
    after = _entries(eng, mirror_posting["id"])
    assert len(after) == len(before)
    for orig, rev in zip(before, after):
        assert rev["account_id"] == orig["account_id"]
        assert rev["party_id"] == orig["party_id"]
        assert rev["debit"] == orig["credit"]
        assert rev["credit"] == orig["debit"]
        assert rev["currency"] == orig["currency"]


def test_cancel_bill_refuses_second_cancel(books):
    eng, owner = books
    number = _record(eng, owner)
    card = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "already_cancelled", out
    assert number in out["text"], out


def test_cancel_bill_refuses_has_payments_naming_payment(books):
    eng, owner = books
    number = _record(eng, owner)
    card = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "300.00"}, owner)
    assert card["kind"] == "card", card
    paid = door.approve(eng, card["card_id"], card["digest"], owner)
    assert paid["kind"] == "posted", paid
    pay_number = paid["data"]["number"]
    out = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "has_payments", out
    assert pay_number in out["text"], out
    assert _bill(eng, number)["status"] == "submitted"


def test_cancel_bill_dated_today_by_default_never_before_bill(books):
    eng, owner = books
    number = _record(eng, owner)
    out = door.act(eng, "cancel_bill", {"bill": number, "date": "2026-11-09"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "reversal_before_original", out
    out = door.act(eng, "cancel_bill", {"bill": number, "date": "2026-11-18"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "future_date", out
    assert _bill(eng, number)["status"] == "submitted"


def test_delete_draft_bill_removes_draft_and_lines(books):
    eng, owner = books
    number = _record(eng, owner, amount="50.00", submit=False)
    bill = _bill(eng, number)
    assert bill["status"] == "draft"
    with eng.connect() as conn:
        lines = conn.execute(select(t.purchase_bill_line.c.id).where(
            t.purchase_bill_line.c.bill_id == bill["id"])).scalars().all()
        assert len(lines) == 1
        assert conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == "supplier_bill",
            m.posting.c.voucher_id == bill["id"])).first() is None
    card = door.act(eng, "delete_draft_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        assert conn.execute(select(t.purchase_bill.c.id).where(
            t.purchase_bill.c.number == number)).first() is None
        assert conn.execute(select(t.purchase_bill_line.c.id).where(
            t.purchase_bill_line.c.bill_id == bill["id"])).first() is None


def test_delete_draft_bill_refuses_submitted_naming_cancel(books):
    eng, owner = books
    number = _record(eng, owner)
    out = door.act(eng, "delete_draft_bill", {"bill": number}, owner)
    assert out["kind"] == "refusal", out
    assert "cancel_bill" in out["text"], out
    assert _bill(eng, number)["status"] == "submitted"


@pytest.mark.postgres_only("database triggers")
def test_guards_refuse_raw_cancel_without_mirror(books):
    eng, owner = books
    bill = _bill(eng, _record(eng, owner))
    with pytest.raises(DBAPIError, match="cancelled only"):
        with eng.begin() as conn:
            conn.execute(t.purchase_bill.update().where(
                t.purchase_bill.c.id == bill["id"]).values(status="cancelled"))
    assert _bill(eng, bill["number"])["status"] == "submitted"


def test_cancel_bill_refuses_draft_naming_delete(books):
    eng, owner = books
    number = _record(eng, owner, amount="50.00", submit=False)
    out = door.act(eng, "cancel_bill", {"bill": number}, owner)
    assert out["kind"] == "refusal", out
    assert "delete_draft_bill" in out["text"], out
    assert _bill(eng, number)["status"] == "draft"
