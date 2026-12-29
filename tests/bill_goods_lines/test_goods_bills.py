"""Goods lines on bills through the door, on fresh made-up books.

A plain bill records, submits and cancels exactly as today; a goods
line without an order, in another currency, or with a goods receipt that
is not owed is refused before anything is written.
"""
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
SUPPLIER = "Harbor Metals"
ITEM = "Copper Widget"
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
            "name": "Goods Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_item", {"name": ITEM, "price": "45.00",
                                          "unit": "each", "kind": "stock",
                                          "valuation_method": "fifo"}, owner)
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


def test_plain_bill_records_submits_and_cancels_as_today(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Record a supplier bill"
    rows = _rows(card)
    assert rows["Supplier"]["value"] == SUPPLIER
    assert rows["Electricity"]["amounts"] == ["250.00"]
    assert rows["Total"]["amounts"] == ["250.00"]
    assert [b["amount"] for b in card["books"]] == ["250.00", "250.00"]
    assert card.get("filled_in", []) == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "250.00"}
    assert posted["ledger"][0]["lines"] == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "250.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "250.00", "party": SUPPLIER}]
    assert _payable(eng, "BILL-2026-00001")["outstanding"] == Decimal("250.00")
    draft = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "10.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": False}, owner)
    assert draft["kind"] == "card", draft
    assert door.approve(eng, draft["card_id"], draft["digest"], owner)["kind"] == "posted"
    assert _bill(eng, "BILL-2026-00002")["status"] == "draft"
    submit = door.act(eng, "submit_bill", {"bill": "BILL-2026-00002"}, owner)
    assert submit["kind"] == "card", submit
    assert door.approve(eng, submit["card_id"], submit["digest"], owner)["kind"] == "posted"
    assert _bill(eng, "BILL-2026-00002")["status"] == "submitted"
    cancel = door.act(eng, "cancel_bill", {"bill": "BILL-2026-00001"}, owner)
    assert cancel["kind"] == "card", cancel
    assert door.approve(eng, cancel["card_id"], cancel["digest"], owner)["kind"] == "posted"
    assert _bill(eng, "BILL-2026-00001")["status"] == "cancelled"
    with eng.connect() as conn:
        mirror = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == "supplier_bill:reversal")).mappings().one()
        assert dict(mirror)["voucher_id"] == _bill(eng, "BILL-2026-00001")["id"]


def test_goods_refusals_change_nothing(books):
    eng, owner = books
    goods = {"item": ITEM, "quantity": "2"}
    cases = [
        ({"supplier": SUPPLIER, "lines": [
            {"account": "Electricity", "amount": "10.00", "item": ITEM, "quantity": "2"}],
          "date": BILL_DATE}, "bill_line_mixed"),
        ({"supplier": SUPPLIER, "lines": [{}], "date": BILL_DATE}, "bill_line_mixed"),
        ({"supplier": SUPPLIER, "lines": [{"account": "Electricity"}], "date": BILL_DATE},
         "bill_line_mixed"),
        ({"supplier": SUPPLIER, "lines": [{"amount": "10.00"}], "date": BILL_DATE},
         "bill_line_mixed"),
        ({"supplier": SUPPLIER, "lines": [goods], "date": BILL_DATE, "currency": "EUR"},
         "goods_line_currency"),
        ({"supplier": SUPPLIER, "lines": [goods], "date": BILL_DATE,
          "goods_received": "GR-2026-00001"}, "goods_receipt_unknown"),
        ({"supplier": SUPPLIER, "lines": [goods], "date": BILL_DATE}, "goods_line_no_order"),
        ({"supplier": SUPPLIER, "lines": [dict(goods, order="PO-2026-00009")], "date": BILL_DATE},
         "order_unknown"),
    ]
    for fields, code in cases:
        before = snapshot(eng)
        out = door.act(eng, "record_bill", fields, owner)
        assert out["kind"] == "refusal" and out["code"] == code, out
        assert changes(before, snapshot(eng)) == {}


def test_a_goods_line_with_a_goods_receipt_that_is_not_owed_is_refused(books):
    eng, owner = books
    before = snapshot(eng)
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"item": ITEM, "quantity": "2"}], "date": BILL_DATE,
        "goods_received": "GR-2026-00001"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "goods_receipt_unknown", out
    assert out["text"] == f"I can't find goods receipt 'GR-2026-00001' still owed to {SUPPLIER}.", out
    assert changes(before, snapshot(eng)) == {}


def test_no_open_order_names_item_supplier_and_next_step(books):
    eng, owner = books
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"item": ITEM, "quantity": "2"}],
        "date": BILL_DATE}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "goods_line_no_order", out
    assert out["text"] == (f"{ITEM} is on no open order of {SUPPLIER}. "
                            "If the goods were ordered, name the order. If they came without an order, record "
                            "the delivery first with record_goods_received, then send goods_received with its "
                            "number."), out
    assert out["next_action"] == "record_goods_received", out


def test_goods_line_in_eur_is_refused_in_books_currency_words(books):
    eng, owner = books
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"item": ITEM, "quantity": "2"}],
        "date": BILL_DATE, "currency": "EUR"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "goods_line_currency", out
    assert out["text"] == "Goods lines are in USD only, but this bill is in EUR.", out
