"""Goods-received filled-ins through the door, on made-up books with the test mark."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_stock import service as stock

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Circuit Board"
WAREHOUSE = "Main Warehouse"


@pytest.fixture
def filled_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Filled Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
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


def _filled(card):
    return {entry["field"]: entry["value"] for entry in card.get("filled_in", [])}


def test_no_date_no_warehouse_lists_both_and_posts(filled_books):
    eng, owner = filled_books
    assert door.books_marked(eng) is True
    before = snapshot(eng)
    card = door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"}],
        "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    assert _filled(card) == {"date": TODAY, "warehouse": WAREHOUSE}, card.get("filled_in")
    assert len(card["filled_in"]) == 2
    rows = _rows(card)
    assert rows[ITEM]["amounts"] == ["30.00", "300.00"], rows[ITEM]
    assert rows["Total"]["amounts"] == ["300.00"], rows["Total"]
    assert rows["Total owed"]["amounts"] == ["300.00"], rows["Total owed"]
    assert [book["amount"] for book in card["books"]] == ["300.00", "300.00"]
    assert "1300 Inventory" in card["books"][0]["text"] and "debit" in card["books"][0]["text"]
    assert "2100 Accounts Payable" in card["books"][1]["text"] and "credit" in card["books"][1]["text"]
    assert SUPPLIER in card["books"][1]["text"]
    diff = changes(before, snapshot(eng))
    assert set(diff) == {"approval"}, diff
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "GR-2026-00001"
    assert posted["data"]["posting_date"] == TODAY
    assert len(posted["ledger"]) == 1
    lines = posted["ledger"][0]["lines"]
    assert lines == [
        {"account": "1300", "name": "Inventory", "side": "debit",
         "amount": "300.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "300.00", "party": SUPPLIER}]
    assert sorted(line["amount"] for line in lines) == sorted(book["amount"] for book in card["books"])


def test_sent_date_and_warehouse_list_nothing_and_post_same(filled_books):
    eng, owner = filled_books
    before = snapshot(eng)
    card = door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER, "date": TODAY,
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"}],
        "warehouse": WAREHOUSE, "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    assert card.get("filled_in", []) == [], card.get("filled_in")
    rows = _rows(card)
    assert rows[ITEM]["amounts"] == ["30.00", "300.00"]
    assert rows["Total"]["amounts"] == ["300.00"]
    assert [book["amount"] for book in card["books"]] == ["300.00", "300.00"]
    diff = changes(before, snapshot(eng))
    assert set(diff) == {"approval"}, diff
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "GR-2026-00001"
    lines = posted["ledger"][0]["lines"]
    assert [(line["account"], line["side"], line["amount"], line["party"]) for line in lines] == [
        ("1300", "debit", "300.00", None), ("2100", "credit", "300.00", SUPPLIER)]


def test_different_warehouses_list_no_warehouse(filled_books):
    eng, owner = filled_books
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Second Warehouse")
    card = door.act(eng, "add_item", {"name": "Copper Wire", "price": "28.00",
                                     "unit": "each", "kind": "stock",
                                     "valuation_method": "fifo",
                                     "warehouse": "Second Warehouse"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with eng.connect() as conn:
        second = conn.execute(select(m.item.c.id).where(m.item.c.name == "Copper Wire")).scalar_one()
    assert second is not None
    card = door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"},
                  {"item": "Copper Wire", "quantity": "5", "rate": "10.00"}],
        "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    assert _filled(card) == {"date": TODAY}, card.get("filled_in")
