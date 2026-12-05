"""Own books with a supplier and stock items for the trace reads, run through the door."""
from __future__ import annotations

import pytest
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
GLASS = "Glass Jar"
PUMP = "Pump"
WIDGET = "Widget"
MAIN = "Main Warehouse"


@pytest.fixture
def trace_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Trace Test Co", "currency": "USD",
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


def add_customer(eng, owner, name):
    card = door.act(eng, "add_customer", {"name": name}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def add_item(eng, owner, name, price, **marks):
    card = door.act(eng, "add_item", {"name": name, "price": price, "unit": "each", "kind": "stock",
                                      "valuation_method": "fifo", **marks}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def receive(eng, owner, lines, warehouse=MAIN):
    card = door.act(eng, "record_goods_received", {
        "supplier": SUPPLIER, "lines": lines, "warehouse": warehouse,
        "settlement": "still_owed"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def invoice(eng, owner, customer, items):
    card = door.act(eng, "create_invoice", {"customer": customer, "items": items}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def write_off(eng, owner, **fields):
    card = door.act(eng, "write_off_stock", dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def trace(eng, owner, **fields):
    out = door.act(eng, "trace_lot", fields, owner)
    assert out["kind"] == "read", out
    return out


def serial(eng, owner, **fields):
    out = door.act(eng, "get_serial", fields, owner)
    assert out["kind"] == "read", out
    return out


def amounts_of(out):
    return [(a["what"], a["of"], a["value"]) for a in out["amounts"]]
