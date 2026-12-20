"""The purchase receipt cancel follows the bins the receipt put its goods away into.

A receipt line that names a bin puts its accepted goods away into it. Cancelling the receipt takes them out of that
same bin, so the bin figures, the stock and the books come back to what they were before the receipt, and another
bin's stock is untouched. The card's bin rows name every place the goods leave: each bin with its quantity, in code
order, then the part that leaves the stock outside bins; an item that no bin holds gets no bin row. A put-away bin
that no longer holds the goods refuses the cancel in words that name the bin, until they are moved back.

The worked example, on the demo books' Stark Manufacturing: Main Warehouse, the default, with bins A-01 and B-02;
Circuit Board under moving average, 40 of them received into B-02 at 30.00; Copper Wire, kept in no bin, at 18.00.
Every figure below is quantity times rate: 50 x 30.00 = 1,500.00, 20 x 30.00 = 600.00, 10 x 18.00 = 180.00, a
receipt of 2,280.00; 30 x 30.00 = 900.00 and 10 x 30.00 = 300.00, a receipt of 1,200.00."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_stock import service as stock
from erpclaw_stock.bins import bin_quantities

D = Decimal
SUPPLIER = "Elm Bearing Foundry"
MAIN = "Main Warehouse"
BOARD = "Circuit Board"
WIRE = "Copper Wire"


@pytest.fixture
def books(engine, monkeypatch):
    """The demo books with Main Warehouse and its two bins, the supplier, both items kept in stock, and 40 Circuit
    Board received into B-02."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, MAIN, default=True)
        for name in (BOARD, WIRE):
            stock.make_stock_item(ctx, _item_id(conn, name), "moving_average")
    owner = door.person(engine, "owner")
    posted(engine, owner, "add_supplier", name=SUPPLIER)
    for code in ("A-01", "B-02"):
        posted(engine, owner, "add_bin", warehouse=MAIN, code=code)
    received(engine, owner, [(BOARD, "40", "30.00")], [{"line": 1, "received": "40", "bin": "B-02"}])
    return engine, owner


def _item_id(conn, name: str) -> str:
    return conn.execute(select(m.item.c.id).where(m.item.c.name == name)).scalar_one()


def posted(engine, owner, action: str, **fields) -> tuple[dict, dict]:
    """The card through the door and its approval, which must post."""
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


def received(engine, owner, ordered: list[tuple[str, str, str]], lines: list[dict]) -> tuple[str, str]:
    """A purchase order of (item, quantity, rate) lines, received on these receipt lines; the order's number and the
    receipt's."""
    _, order = posted(engine, owner, "create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                      lines=[{"item": i, "quantity": q, "rate": r} for i, q, r in ordered])
    _, receipt = posted(engine, owner, "receive_purchase_order", order=order["data"]["number"], lines=lines)
    return order["data"]["number"], receipt["data"]["number"]


def moved(engine, owner, quantity: str, from_bin: str, to_bin: str) -> None:
    posted(engine, owner, "move_between_bins", warehouse=MAIN, item=BOARD, quantity=quantity, from_bin=from_bin,
           to_bin=to_bin)


def stock_of(engine, item: str) -> dict:
    """The item in Main Warehouse: what each bin holds, the stock outside bins, and the head's quantity and value."""
    with engine.connect() as conn:
        found = bin_quantities(company_ctx(conn), _item_id(conn, item), _warehouse_id(conn))
    return {**{p["code"]: p["qty"] for p in found["bins"]}, "unassigned": found["unassigned"]["qty"],
            "on hand": found["on_hand"], "value": found["value"]}


def _warehouse_id(conn) -> str:
    from erpclaw_stock import tables as t

    return conn.execute(select(t.warehouse.c.id).where(t.warehouse.c.name == MAIN)).scalar_one()


def balances(engine) -> dict[str, Decimal]:
    """Each account's debit less credit over the whole books."""
    le, acc = m.ledger_entry, m.account
    with engine.connect() as conn:
        rows = conn.execute(select(acc.c.number, le.c.debit, le.c.credit).join(
            acc, (acc.c.company_id == le.c.company_id) & (acc.c.id == le.c.account_id))).all()
    net: dict[str, Decimal] = {}
    for number, debit, credit in rows:
        net[number] = net.get(number, D(0)) + D(debit or 0) - D(credit or 0)
    return {number: amount for number, amount in net.items() if amount != 0}


def order_status(engine, number: str) -> str:
    from erpclaw_purchases.order_tables import purchase_order

    with engine.connect() as conn:
        return conn.execute(select(purchase_order.c.status).where(purchase_order.c.number == number)).scalar_one()


def said_of_bins(card: dict) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == "Bins"]


def test_a_receipt_cancel_takes_the_goods_out_of_the_bins_they_were_put_away_into(books):
    """A receipt of three lines, 50 Circuit Board put away into A-01, 20 left outside bins and 10 Copper Wire, is
    cancelled: the card names A-01 and the stock outside bins, and says nothing of bins for Copper Wire; the cancel
    takes the 50 out of A-01, B-02 keeps its 40, and the stock and the books are as before the receipt. A receipt put
    away into A-01 and B-02, whose goods were then moved out of A-01, is refused in words naming A-01, with nothing
    written; once the goods are back in A-01, its cancel names both bins, in code order, and empties what it put
    away."""
    engine, owner = books
    before = stock_of(engine, BOARD)
    assert before == {"A-01": D(0), "B-02": D(40), "unassigned": D(0), "on hand": D(40), "value": D("1200.00")}
    books_before = balances(engine)

    order, receipt = received(engine, owner, [(BOARD, "70", "30.00"), (WIRE, "10", "18.00")], [
        {"line": 1, "received": "50", "bin": "A-01"}, {"line": 1, "received": "20"}, {"line": 2, "received": "10"}])
    assert stock_of(engine, BOARD) == {"A-01": D(50), "B-02": D(40), "unassigned": D(20), "on hand": D(110),
                                       "value": D("3300.00")}
    assert stock_of(engine, WIRE)["on hand"] == D(10)

    card = door.act(engine, "cancel_purchase_receipt", {"receipt": receipt}, owner)
    assert card["kind"] == "card", card
    assert said_of_bins(card) == ["50 unit of Circuit Board leave bin A-01 of Main Warehouse.",
                                  "20 unit of Circuit Board leave stock outside bins in Main Warehouse."]
    labels = [row["label"] for row in card["rows"]]
    assert labels.index("Bins") > labels.index(WIRE) and labels.index("Total") == labels.index("Bins") + 2
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    assert out["ledger"][0]["lines"] == [
        {"account": "1300", "name": "Inventory", "side": "credit", "amount": "2280.00", "party": None},
        {"account": "2300", "name": "Stock Received Not Billed", "side": "debit", "amount": "2280.00",
         "party": None}]
    assert stock_of(engine, BOARD) == before
    assert stock_of(engine, WIRE)["on hand"] == D(0)
    assert balances(engine) == books_before
    assert order_status(engine, order) == "submitted"

    _, receipt = received(engine, owner, [(BOARD, "40", "30.00")], [
        {"line": 1, "received": "30", "bin": "A-01"}, {"line": 1, "received": "10", "bin": "B-02"}])
    moved(engine, owner, "25", "A-01", "B-02")
    put_away = stock_of(engine, BOARD)
    assert put_away == {"A-01": D(5), "B-02": D(75), "unassigned": D(0), "on hand": D(80), "value": D("2400.00")}
    books_put_away = balances(engine)
    no = door.act(engine, "cancel_purchase_receipt", {"receipt": receipt}, owner)
    assert (no["kind"], no["code"], no["text"]) == (
        "refusal", "bin_short", "This reversal takes 30 unit of Circuit Board out of bin A-01 of Main Warehouse, "
        "where they went in; the bin now holds 5 unit. Move them back into bin A-01 first, then reverse.")
    assert stock_of(engine, BOARD) == put_away
    assert balances(engine) == books_put_away

    moved(engine, owner, "25", "B-02", "A-01")
    card, _ = posted(engine, owner, "cancel_purchase_receipt", receipt=receipt)
    assert said_of_bins(card) == ["30 unit of Circuit Board leave bin A-01 of Main Warehouse.",
                                  "10 unit of Circuit Board leave bin B-02 of Main Warehouse."]
    assert stock_of(engine, BOARD) == before
    assert balances(engine) == books_before
