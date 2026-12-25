"""A freight finds each unit of its delivery wherever it is now, and sends the share of the units that left to
cost of goods.

One delivery of 10 Widget at 2.00 and a freight of 10.00, so 1.00 for each unit. Before the freight: 1 moved to
Second Store (same stock account), 2 moved to Far Store (its own stock account), 2 sold, 1 written off, 1 sent back
to the supplier, 1 sold and brought back by the customer, and a count that finds 1 more. Held: 3 in Main (with the
one that came back), 1 in Second, 2 in Far: 6.00 into stock where they are, 4.00 to cost of goods, and nothing
stays in the freight account. The same figures under FIFO and moving average. Parts made into a kit take their
share into the kit, and a take-apart brings them back as goods of their delivery.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from landed_cost_books import (SUPPLIER, book_figures, check_ok, company, extra_stock_account, figures, head_of,
                               landed_posting, make_item, make_warehouse, play, propose, receive_gr, record_bill, sell,
                               setup_books)
from landed_cost_reversal_books import balance

PLACES = ("Main Warehouse", "Second Store", "Far Store")


def _deliver(engine, cid) -> str:
    """10 Widget at 2.00 ordered and received into Main Warehouse: the receipt's number."""
    order = play(engine, cid, {"supplier": SUPPLIER, "delivery_date": "2026-10-30",
                               "lines": [{"item": "Widget", "quantity": "10", "rate": "2.00"}]},
                 "create_purchase_order")[1].data["number"]
    return play(engine, cid, {"order": order, "warehouse": "Main Warehouse",
                              "lines": [{"item": "Widget", "received": "10"}]},
                "receive_purchase_order")[1].data["number"]


def _money(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _move(engine, cid, target: str, qty: str) -> None:
    play(engine, cid, {"source": "Main Warehouse", "target": target,
                       "lines": [{"item": "Widget", "quantity": qty}]}, "move_stock")


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_one_table_of_where_the_goods_went(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_warehouse(engine, cid, "Second Store")
    make_warehouse(engine, cid, "Far Store", extra_stock_account(engine, cid, "1310", "Far Stock"))
    receipt = _deliver(engine, cid)
    _move(engine, cid, "Second Store", "1")                                       # moved
    _move(engine, cid, "Far Store", "2")                                          # moved to another account
    sell(engine, cid, "Widget", "2", "5.00", warehouse="Main Warehouse")          # sold
    play(engine, cid, {"item": "Widget", "quantity": "1", "warehouse": "Main Warehouse",
                       "reason": "broken"}, "write_off_stock")                   # written off
    play(engine, cid, {"receipt": receipt, "lines": [{"line": 1, "quantity": "1"}]},
         "return_to_supplier")                                                    # sent back
    invoice = sell(engine, cid, "Widget", "1", "5.00", warehouse="Main Warehouse")[1].data["number"]
    play(engine, cid, {"invoice": invoice, "items": [{"item": "Widget", "quantity": "1"}]},
         "create_credit_note")                                                    # came back
    play(engine, cid, {"lines": [{"item": "Widget", "warehouse": "Main Warehouse", "counted": "4"}]},
         "record_stock_count")                                                    # found
    before = {place: head_of(engine, cid, "Widget", place) for place in PLACES}
    assert [qty for qty, _ in before.values()] == ["4", "1", "2"]
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    args = {"receipts": [receipt], "charge": "10.00", "bill": "BILL-2026-00001"}

    card = propose(engine, cid, args)

    assert card.status == "card", card.text
    label = f"Widget ({receipt} line 1)"
    line = next(value for name, value in card.card["lines"] if name == label)
    assert line == "10 received, 6 on hand; share 10.00; 6.00 to stock, 4.00 to cost of goods"
    assert figures(card, label) == ["10", "6", "10.00", "6.00", "4.00"]
    places = {name: value for name, value in card.card["lines"] if name in PLACES}
    assert places == {"Main Warehouse": "3: 3.00", "Second Store": "1: 1.00", "Far Store": "2: 2.00"}
    assert figures(card, "Main Warehouse") == ["3", "3.00"]
    assert figures(card, "Far Store") == ["2", "2.00"]
    assert figures(card, "To stock") == ["6.00"]
    assert figures(card, "To cost of goods") == ["4.00"]
    assert sorted(book_figures(card)) == ["10.00", "2.00", "4.00", "4.00"]

    out = play(engine, cid, args)[1]

    assert out.text == "Spread 10.00 USD of freight as LC-2026-00001: 6.00 USD to stock, 4.00 USD to cost of goods."
    assert [(a["what"], a["value"]) for a in out.amounts] == [
        ("charge", "10.00"), ("to_stock", "6.00"), ("to_cost_of_goods", "4.00")]
    assert landed_posting(engine, cid, "LC-2026-00001") == [
        ("1300", "debit", "4.00"), ("1310", "debit", "2.00"), ("5100", "debit", "4.00"), ("6010", "credit", "10.00")]
    gained = {place: str(_money(head_of(engine, cid, "Widget", place)[1]) - _money(before[place][1]))
              for place in PLACES}
    assert gained == {"Main Warehouse": "3.00", "Second Store": "1.00", "Far Store": "2.00"}
    assert balance(engine, cid, "6010") == "0.00"
    check_ok(engine, cid)


def test_a_freight_on_goods_that_are_all_sold_goes_to_cost_of_goods(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receipt = _deliver(engine, cid)
    sell(engine, cid, "Widget", "10", "5.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    cost_before = balance(engine, cid, "5100")

    out = play(engine, cid, {"receipts": [receipt], "charge": "10.00", "bill": "BILL-2026-00001"})[1]

    assert out.text.endswith("0.00 USD to stock, 10.00 USD to cost of goods.")
    assert landed_posting(engine, cid, "LC-2026-00001") == [("5100", "debit", "10.00"), ("6010", "credit", "10.00")]
    assert Decimal(balance(engine, cid, "5100")) - Decimal(cost_before) == Decimal("10.00")
    assert balance(engine, cid, "6010") == "0.00"
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_freight_follows_the_parts_into_a_kit_and_back_out(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_item(engine, cid, "Box", rate="50.00", method=method)
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    play(engine, cid, {"finished_item": "Box", "warehouse": "Main Warehouse",
                       "lines": [{"component": "Widget", "qty": "2"}]}, "mfg_bom_save")
    play(engine, cid, {"item": "Box", "quantity": "2"}, "build_kit")  # 4 Widget into 2 Box
    sell(engine, cid, "Box", "1", "20.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "6.00"}])
    args = {"receipts": [receipt], "charge": "10.00", "bill": "BILL-2026-00001"}

    card = propose(engine, cid, args)

    label = f"Widget ({receipt} line 1)"
    assert figures(card, label) == ["10", "8", "10.00", "8.00", "2.00"]
    places = {name: value for name, value in card.card["lines"] if "Warehouse" in name}
    assert places == {"Main Warehouse": "6: 6.00", "Box in Main Warehouse": "2: 2.00"}
    play(engine, cid, args)
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("6", "18.00")
    assert head_of(engine, cid, "Box", "Main Warehouse") == ("1", "6.00")
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")  # the 2 Widget come back
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("8", "24.00")
    card = propose(engine, cid, {"receipts": [receipt], "charge": "6.00", "bill": "BILL-2026-00002"})
    assert figures(card, label) == ["10", "8", "6.00", "4.80", "1.20"]
    check_ok(engine, cid)


def test_a_bill_booked_on_cost_of_goods_gives_one_line_there(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    sell(engine, cid, "Widget", "4", "5.00")
    record_bill(engine, cid, [{"account": "5100", "amount": "10.00"}])
    cost_before = balance(engine, cid, "5100")

    play(engine, cid, {"receipts": [receipt], "charge": "10.00", "bill": "BILL-2026-00001"})

    assert landed_posting(engine, cid, "LC-2026-00001") == [("1300", "debit", "6.00"), ("5100", "credit", "6.00")]
    assert Decimal(balance(engine, cid, "5100")) - Decimal(cost_before) == Decimal("-6.00")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("6", "18.00")
    check_ok(engine, cid)
