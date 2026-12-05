"""A return's two costs through the door, on fresh made-up books: the receipt cost and what leaves stock.

The 2300 leg carries the receipt cost; inventory carries what leaves stock; the gap between them posts
to the price variance account, a debit when stock gave more, a credit when less.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
CUSTOMER = "Acme Corporation"
ITEM = "Circuit Board"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Cost Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_customer", {"name": CUSTOMER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


def _stock_item(eng, owner, method):
    _posted(eng, owner, "add_item", {"name": ITEM, "unit": "each", "price": "30.00",
                                     "kind": "stock", "valuation_method": method,
                                     "warehouse": "Main Warehouse"})


def _order(eng, owner, qty, rate):
    _, out = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": qty, "rate": rate}]})
    return out["data"]["number"]


def _receive(eng, owner, order, received):
    _, out = _posted(eng, owner, "receive_purchase_order",
                     {"order": order, "lines": [{"item": ITEM, "received": received}]})
    return out["data"]["number"]


def _sell(eng, owner, qty):
    _posted(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": ITEM, "quantity": qty, "rate": "50.00"}]})


def _posting_lines(eng, voucher_type):
    with eng.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == voucher_type).order_by(m.posting.c.seq.desc())).mappings().first()
        assert posting is not None
        rows = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.account.c.number)).mappings().all()
    out = []
    for row in rows:
        side = "debit" if row["debit"] != 0 else "credit"
        out.append((row["number"], side, format(row["debit"] or row["credit"], "f")))
    return out


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def test_moving_average_cap_posts_variance_credit(books):
    eng, owner = books
    _stock_item(eng, owner, "moving_average")
    first = _receive(eng, owner, _order(eng, owner, "10", "30.00"), "10")
    _receive(eng, owner, _order(eng, owner, "10", "10.00"), "10")
    _sell(eng, owner, "15")
    card, out = _posted(eng, owner, "return_to_supplier", {
        "receipt": first, "lines": [{"item": ITEM, "quantity": "4", "reason": "failed testing"}]})
    assert out["data"] == {"number": "RTN-2026-00001", "total": "120.00"}
    assert _posting_lines(eng, "purchase_return") == [("1300", "credit", "100.00"),
                                                      ("2300", "debit", "120.00"),
                                                      ("5220", "credit", "20.00")]
    rows = _rows(card)
    assert rows["Total"]["amounts"] == ["120.00"]
    assert sorted(b["amount"] for b in card["books"]) == ["100.00", "120.00", "20.00"]
    assert rows[f"{ITEM} on hand after"]["value"] == "1 each"


def test_moving_average_emptying_posts_variance_debit(books):
    eng, owner = books
    _stock_item(eng, owner, "moving_average")
    first = _receive(eng, owner, _order(eng, owner, "10", "10.00"), "10")
    _receive(eng, owner, _order(eng, owner, "10", "30.00"), "10")
    _sell(eng, owner, "10")
    card, out = _posted(eng, owner, "return_to_supplier", {
        "receipt": first, "lines": [{"item": ITEM, "quantity": "10", "reason": "wrong revision"}]})
    assert out["data"] == {"number": "RTN-2026-00001", "total": "100.00"}
    assert _posting_lines(eng, "purchase_return") == [("1300", "credit", "200.00"),
                                                      ("2300", "debit", "100.00"),
                                                      ("5220", "debit", "100.00")]
    rows = _rows(card)
    assert rows["Total"]["amounts"] == ["100.00"]
    assert sorted(b["amount"] for b in card["books"]) == ["100.00", "100.00", "200.00"]
    assert rows[f"{ITEM} on hand after"]["value"] == "0 each"


def test_fifo_partly_sold_layer_takes_oldest_next(books):
    eng, owner = books
    _stock_item(eng, owner, "fifo")
    first = _receive(eng, owner, _order(eng, owner, "10", "30.00"), "10")
    _receive(eng, owner, _order(eng, owner, "10", "10.00"), "10")
    _sell(eng, owner, "12")
    card, out = _posted(eng, owner, "return_to_supplier", {
        "receipt": first, "lines": [{"item": ITEM, "quantity": "4", "reason": "failed testing"}]})
    assert out["data"] == {"number": "RTN-2026-00001", "total": "120.00"}
    assert _posting_lines(eng, "purchase_return") == [("1300", "credit", "40.00"),
                                                      ("2300", "debit", "120.00"),
                                                      ("5220", "credit", "80.00")]
    rows = _rows(card)
    assert rows[ITEM]["amounts"] == ["120.00"]
    assert rows["Total"]["amounts"] == ["120.00"]
    assert rows[f"{ITEM} on hand after"]["value"] == "4 each"
