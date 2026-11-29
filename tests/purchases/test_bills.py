"""Supplier bills through the door, on fresh made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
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


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _payable(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings().one())


def _payables_for_bill(eng, number):
    with eng.connect() as conn:
        return list(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings())


def test_one_line_bill_posts_expense_and_payable(books):
    eng, owner = books
    before = snapshot(eng)
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Record a supplier bill"
    rows = _rows(card)
    assert rows["Supplier"]["value"] == SUPPLIER
    assert rows["Date"]["value"] == "10 Nov 2026"
    assert rows["Due"]["value"] == "10 Dec 2026"
    assert rows["Electricity"]["amounts"] == ["250.00"]
    assert rows["Total"]["amounts"] == ["250.00"]
    assert rows[f"Owed to {SUPPLIER} after this bill"]["amounts"] == ["250.00"]
    assert [b["amount"] for b in card["books"]] == ["250.00", "250.00"]
    assert "Electricity" in card["books"][0]["text"] and "6200" in card["books"][0]["text"]
    assert "Accounts Payable" in card["books"][1]["text"] and SUPPLIER in card["books"][1]["text"]
    assert card.get("filled_in", []) == []
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "250.00"}
    assert posted["text"] == ("Recorded bill BILL-2026-00001 for City Power: 250.00 USD, "
                              "due 10 Dec 2026.")
    assert {(a["what"], a["value"]) for a in posted["amounts"]} == {
        ("total", "250.00"), ("outstanding", "250.00")}
    assert len(posted["ledger"]) == 1
    entry = posted["ledger"][0]
    assert entry["voucher_type"] == "supplier_bill" and entry["date"] == BILL_DATE
    assert entry["lines"] == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "250.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "250.00", "party": SUPPLIER}]
    assert sorted(b["amount"] for b in card["books"]) == sorted(ln["amount"] for ln in entry["lines"])
    item = _payable(eng, "BILL-2026-00001")
    assert item["status"] == "open" and item["outstanding"] == Decimal("250.00")
    assert item["amount"] == Decimal("250.00") and item["due_date"] == date(2026, 12, 10)
    bill = _bill(eng, "BILL-2026-00001")
    assert bill["status"] == "submitted" and bill["total"] == Decimal("250.00")


def test_two_line_bill_totals_110(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "100.00"},
                  {"account": "Phone", "amount": "10.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Total"]["amounts"] == ["110.00"]
    assert [b["amount"] for b in card["books"]] == ["100.00", "10.00", "110.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "110.00"}
    lines = posted["ledger"][0]["lines"]
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in lines] == [
        ("6200", "debit", "100.00", None),
        ("6210", "debit", "10.00", None),
        ("2100", "credit", "110.00", SUPPLIER)]


def test_draft_saves_bill_only(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Phone", "amount": "89.50"}],
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": False}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Save a draft supplier bill"
    assert len(card["books"]) == 1
    assert card["books"][0]["text"] == "Nothing posts to the books until the draft is submitted."
    assert card["books"][0]["amount"] is None
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "89.50"}
    assert posted["text"].startswith("Saved draft bill BILL-2026-00001 for City Power: 89.50 USD, ")
    assert {(a["what"], a["value"]) for a in posted["amounts"]} == {
        ("total", "89.50"), ("outstanding", "0.00")}
    assert posted["ledger"] == []
    bill = _bill(eng, "BILL-2026-00001")
    assert bill["status"] == "draft"
    assert _payables_for_bill(eng, "BILL-2026-00001") == []
    with eng.connect() as conn:
        assert conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "supplier_bill")).all() == []


def test_default_due_date_is_bill_plus_30(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [{"field": "due_date", "value": DUE_DATE, "why": "bill_plus_30",
        "text": f"{DUE_DATE}: you did not send due_date, so bill date plus 30 days is used."}]
    assert _rows(card)["Due"]["value"] == "10 Dec 2026"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _bill(eng, "BILL-2026-00001")["due_date"] == date(2026, 12, 10)
    assert _payable(eng, "BILL-2026-00001")["due_date"] == date(2026, 12, 10)


def test_refusals_change_nothing(books):
    eng, owner = books
    cases = [
        ({"supplier": "Unknown Supplier", "lines": [{"account": "Electricity", "amount": "10.00"}],
          "date": BILL_DATE}, "supplier_unknown"),
        ({"supplier": SUPPLIER, "lines": [{"account": "6000", "amount": "10.00"}],
          "date": BILL_DATE}, "account_not_expense"),
        ({"supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "10.00"}],
          "date": BILL_DATE, "due_date": "2026-11-09"}, "due_before_bill"),
        ({"supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "10.00"}],
          "date": "2026-11-16"}, "future_date"),
        ({"supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "0"}],
          "date": BILL_DATE}, "bad_amount"),
    ]
    for fields, code in cases:
        before = snapshot(eng)
        out = door.act(eng, "record_bill", fields, owner)
        assert out["kind"] == "refusal" and out["code"] == code, out
        assert changes(before, snapshot(eng)) == {}


def test_duplicate_reference_warns_and_posts(books):
    eng, owner = books
    first = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "50.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE, "reference": "CP-123"}, owner)
    assert first["kind"] == "card" and first["warnings"] == [], first
    assert door.approve(eng, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "60.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE, "reference": "CP-123"}, owner)
    assert second["kind"] == "card", second
    assert len(second["warnings"]) == 1
    assert "CP-123" in second["warnings"][0] and "BILL-2026-00001" in second["warnings"][0]
    posted = door.approve(eng, second["card_id"], second["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "BILL-2026-00002"


def test_pay_reversal_and_metric_over_bills(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    read = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert read["kind"] == "read" and read["data"]["value"] == "250.00", read
    pay = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "250.00"}, owner)
    assert pay["kind"] == "card", pay
    paid = door.approve(eng, pay["card_id"], pay["digest"], owner)
    assert paid["kind"] == "posted", paid
    first_number = paid["data"]["number"]
    assert _payable(eng, "BILL-2026-00001")["outstanding"] == Decimal("0.00")
    card2 = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "110.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert door.approve(eng, card2["card_id"], card2["digest"], owner)["kind"] == "posted"
    pay2 = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "60.00"}, owner)
    assert door.approve(eng, pay2["card_id"], pay2["digest"], owner)["kind"] == "posted"
    assert _payable(eng, "BILL-2026-00002")["outstanding"] == Decimal("50.00")
    rev = door.act(eng, "reverse_supplier_payment", {"payment": first_number}, owner)
    assert rev["kind"] == "card", rev
    assert door.approve(eng, rev["card_id"], rev["digest"], owner)["kind"] == "posted"
    assert _payable(eng, "BILL-2026-00001")["outstanding"] == Decimal("250.00")
    final = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert final["kind"] == "read" and final["data"]["value"] == "300.00", final
