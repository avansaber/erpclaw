"""A receipt and a return said in another unit: the order is in each, the owner says boxes.

Purchases turns the said boxes into the order line's unit before it stores the quantity and before it
asks stock, so stock values the line at the order's rate for each unit, and the receipt, the return,
the order and the ledger all count the same units.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Hex Bolt"


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _posted(eng, owner, "set_up_company", {
            "name": "Box Receipt Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_item", {"name": ITEM, "unit": "each", "price": "10.00",
                                         "kind": "stock", "valuation_method": "fifo",
                                         "warehouse": "Main Warehouse"})
        _posted(eng, owner, "add_unit", {"name": "box", "category": "each", "factor": "12"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _posting_lines(eng, voucher_type):
    """(account number, side, amount) of the newest posting of the voucher type, by account number."""
    with eng.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == voucher_type).order_by(m.posting.c.seq.desc())).mappings().first()
        assert posting is not None
        rows = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.account.c.number)).mappings().all()
    return [(row["number"], "debit" if row["debit"] != 0 else "credit",
             format(row["debit"] or row["credit"], "f")) for row in rows]


def _held(eng):
    """The item's quantity and value in stock, over every warehouse."""
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
    return (format(sum(row["qty"] for row in heads), "f"),
            format(sum(row["value"] for row in heads), "f"))


def _receive_two_boxes(eng, owner):
    _, made = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": "24", "rate": "10.00"}]})
    order = made["data"]["number"]
    card, out = _posted(eng, owner, "receive_purchase_order", {
        "order": order, "warehouse": "Main Warehouse",
        "lines": [{"item": ITEM, "received": "2", "unit": "box"}]})
    return order, card, out["data"]["number"]


def test_two_boxes_are_twenty_four_each_at_the_order_rate(books):
    eng, owner = books
    order, card, receipt = _receive_two_boxes(eng, owner)
    rows = _rows(card)
    assert "2 box (24 each)" in rows[ITEM]["value"], rows[ITEM]
    assert rows["Total"]["amounts"] == ["240.00"]
    assert _posting_lines(eng, "purchase_receipt") == [("1300", "debit", "240.00"),
                                                       ("2300", "credit", "240.00")]
    assert _held(eng) == ("24", "240.00")
    got = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert got["kind"] == "read", got
    assert got["data"]["lines"][0]["accepted"] == "24"
    read = door.act(eng, "get_purchase_order", {"order": order}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["lines"][0]["received"] == "24"
    assert read["data"]["lines"][0]["still_due"] == "0"
    assert read["data"]["status"] == "received"


def test_one_box_back_is_twelve_each_out_at_the_receipt_cost(books):
    eng, owner = books
    _, _, receipt = _receive_two_boxes(eng, owner)
    card, out = _posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "1", "unit": "box"}]})
    rows = _rows(card)
    assert rows["Total"]["amounts"] == ["120.00"]
    assert out["data"] == {"number": "RTN-2026-00001", "total": "120.00"}
    assert _posting_lines(eng, "purchase_return") == [("1300", "credit", "120.00"),
                                                      ("2300", "debit", "120.00")]
    assert _held(eng) == ("12", "120.00")
    got = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert got["kind"] == "read", got
    assert got["data"]["lines"][0]["returned"] == "12"


def test_a_box_scan_on_a_return_is_twelve_each(books):
    eng, owner = books
    _posted(eng, owner, "add_barcode", {"code": "BOLTBOX", "item": ITEM, "type": "plain", "unit": "box"})
    _, _, receipt = _receive_two_boxes(eng, owner)
    card, out = _posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "1", "scan": "BOLTBOX"}]})
    assert "1 box (12 each)" in _rows(card)[ITEM]["value"]
    assert out["data"]["total"] == "120.00"
    assert _held(eng) == ("12", "120.00")
    got = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert got["data"]["lines"][0]["returned"] == "12"


def test_rejected_boxes_stay_out_in_each(books):
    eng, owner = books
    _, made = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": "24", "rate": "10.00"}]})
    card, out = _posted(eng, owner, "receive_purchase_order", {
        "order": made["data"]["number"], "warehouse": "Main Warehouse",
        "lines": [{"item": ITEM, "received": "2", "rejected": "1", "unit": "box", "reason": "crushed"}]})
    rows = _rows(card)
    assert rows[ITEM]["value"].startswith("1 box (12 each) accepted at 10.00 = 120.00"), rows[ITEM]
    assert rows[f"Rejected {ITEM}"]["value"] == "1 box (12 each) rejected: 120.00 (crushed)"
    assert _held(eng) == ("12", "120.00")
    got = door.act(eng, "get_goods_receipt", {"receipt": out["data"]["number"]}, owner)
    line = got["data"]["lines"][0]
    assert (line["received"], line["accepted"]) == ("24", "12")
