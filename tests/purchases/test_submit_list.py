"""Submit a draft bill and list what is owed, through the door on fresh made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as t

TODAY = "2026-11-17"
SUPPLIER = "City Power"
LANDLORD = "landlord"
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
        for name in (SUPPLIER, LANDLORD):
            card = door.act(eng, "add_supplier", {"name": name}, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _payable(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings().one())


def _record(eng, owner, supplier, account, amount, bill_date, due_date, submit=True):
    card = door.act(eng, "record_bill", {
        "supplier": supplier, "lines": [{"account": account, "amount": amount}],
        "date": bill_date, "due_date": due_date, "submit": submit}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _submit(eng, owner, number):
    card = door.act(eng, "submit_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    return card, door.approve(eng, card["card_id"], card["digest"], owner)


def _pay(eng, owner, supplier, amount):
    card = door.act(eng, "pay_supplier", {"supplier": supplier, "amount": amount}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _setup_worked_example(eng, owner):
    _record(eng, owner, SUPPLIER, "Electricity", "250.00", BILL_DATE, DUE_DATE, submit=True)
    _record(eng, owner, LANDLORD, "Rent", "1200.00", "2026-10-01", "2026-11-01", submit=True)
    _pay(eng, owner, LANDLORD, "500.00")
    _record(eng, owner, SUPPLIER, "Phone", "89.50", BILL_DATE, DUE_DATE, submit=False)


def test_submit_draft_posts_expense_and_payable(books):
    eng, owner = books
    draft = _record(eng, owner, SUPPLIER, "Electricity", "250.00", BILL_DATE, DUE_DATE, submit=False)
    assert draft["data"]["number"] == "BILL-2026-00001"
    assert _bill(eng, "BILL-2026-00001")["status"] == "draft"
    card, posted = _submit(eng, owner, "BILL-2026-00001")
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "250.00"}
    assert posted["text"] == ("Submitted bill BILL-2026-00001 for City Power: 250.00 USD, "
                              "due 10 Dec 2026.")
    assert [(a["what"], a["value"]) for a in posted["amounts"]] == [("total", "250.00")]
    assert card["title"] == "Submit a draft supplier bill"
    assert [b["amount"] for b in card["books"]] == ["250.00", "250.00"]
    assert len(posted["ledger"]) == 1
    entry = posted["ledger"][0]
    assert entry["voucher_type"] == "supplier_bill" and entry["date"] == BILL_DATE
    assert entry["lines"] == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "250.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "250.00", "party": SUPPLIER}]
    assert _bill(eng, "BILL-2026-00001")["status"] == "submitted"
    item = _payable(eng, "BILL-2026-00001")
    assert item["status"] == "open" and item["outstanding"] == Decimal("250.00")
    assert item["amount"] == Decimal("250.00") and item["due_date"] == date(2026, 12, 10)


def test_submit_refusals_change_nothing(books):
    eng, owner = books
    _record(eng, owner, SUPPLIER, "Electricity", "250.00", BILL_DATE, DUE_DATE, submit=True)
    before = snapshot(eng)
    out = door.act(eng, "submit_bill", {"bill": "BILL-2026-00001"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "not_a_draft", out
    assert changes(before, snapshot(eng)) == {}
    before = snapshot(eng)
    out = door.act(eng, "submit_bill", {"bill": "BILL-2026-00999"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "bill_unknown", out
    assert changes(before, snapshot(eng)) == {}


def test_default_list_shows_open_with_overdue_first(books):
    eng, owner = books
    _setup_worked_example(eng, owner)
    out = door.act(eng, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    assert out["data"] == {"count": 2, "supplier_name": None}
    assert "Open bills: 2" in out["text"]
    assert "1,450.00 USD" in out["text"] and "950.00 USD" in out["text"]
    assert "700.00 USD of it overdue" in out["text"]
    assert "BILL-2026-00002" in out["text"] and "OVERDUE" in out["text"]
    assert "BILL-2026-00001" in out["text"] and "unpaid" in out["text"]
    assert "BILL-2026-00003" not in out["text"]
    overdue_at = out["text"].index("BILL-2026-00002")
    unpaid_at = out["text"].index("BILL-2026-00001")
    assert overdue_at < unpaid_at


def test_status_filters(books):
    eng, owner = books
    _setup_worked_example(eng, owner)
    _pay(eng, owner, SUPPLIER, "250.00")
    paid = door.act(eng, "list_bills", {"status": "paid"}, owner)
    assert paid["kind"] == "read", paid
    assert paid["data"]["count"] == 1
    assert "BILL-2026-00001" in paid["text"] and "BILL-2026-00002" not in paid["text"]
    assert "BILL-2026-00003" not in paid["text"]
    draft = door.act(eng, "list_bills", {"status": "draft"}, owner)
    assert draft["kind"] == "read", draft
    assert draft["data"]["count"] == 1
    assert "BILL-2026-00003" in draft["text"] and "BILL-2026-00001" not in draft["text"]
    everything = door.act(eng, "list_bills", {"status": "all"}, owner)
    assert everything["kind"] == "read", everything
    assert everything["data"]["count"] == 3
    assert "All bills: 3" in everything["text"]
    assert "1,450.00 USD" in everything["text"] and "700.00 USD" in everything["text"]
    assert "1,539.50" not in everything["text"]
    assert "BILL-2026-00003" in everything["text"]


def test_supplier_filter_unknown_and_empty(books):
    eng, owner = books
    fresh = door.act(eng, "list_bills", {}, owner)
    assert fresh["kind"] == "read", fresh
    assert fresh["text"] == "There are no bills yet."
    assert fresh["data"] == {"count": 0, "supplier_name": None}
    _setup_worked_example(eng, owner)
    one = door.act(eng, "list_bills", {"supplier": SUPPLIER}, owner)
    assert one["kind"] == "read", one
    assert one["data"] == {"count": 1, "supplier_name": SUPPLIER}
    assert "BILL-2026-00001" in one["text"] and "BILL-2026-00002" not in one["text"]
    unknown = door.act(eng, "list_bills", {"supplier": "Unknown Supplier"}, owner)
    assert unknown["kind"] == "refusal" and unknown["code"] == "supplier_unknown", unknown


def test_manifest_declares_currency_uses_and_home_books_need_no_currency(books):
    from erpclaw_core.plugins import declares_service
    from erpclaw_purchases import MANIFEST

    assert declares_service("purchases", "currency.lookup_rate") is True
    assert declares_service("purchases", "currency.convert") is True
    uses = [u for u in MANIFEST.uses if u.startswith("currency.")]
    assert len(uses) == 2 and all(u.endswith("?") for u in uses)
    eng, owner = books
    from erpclaw_core import plugins

    with eng.begin() as conn:
        plugins.disable_plugin(conn, "currency")
    draft = _record(eng, owner, SUPPLIER, "Electricity", "250.00", BILL_DATE, DUE_DATE, submit=False)
    assert draft["data"]["number"] == "BILL-2026-00001"
    _, posted = _submit(eng, owner, "BILL-2026-00001")
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "250.00"}
    out = door.act(eng, "list_bills", {}, owner)
    assert out["kind"] == "read" and out["data"]["count"] == 1, out
    assert "BILL-2026-00001" in out["text"]
