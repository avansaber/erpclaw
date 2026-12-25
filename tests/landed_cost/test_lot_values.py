"""The value of a lot is its part of the stock value, with freight, under both methods.

Lot A came in with 10 at 1.00, lot B with 10 at 3.00, and 10.00 of freight went on the delivery of lot B. The stock
holds 50.00. FIFO: lot A is worth its own cost group, 10.00, and lot B is worth 40.00. Average cost: each unit is
worth the same, so the lots split 50.00 by quantity, 25.00 and 25.00. After 10 of lot A are sold the stock holds
what is left, and the lots still add up to it. The stock list and the count plan show the same figures.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core.db import metadata

from landed_cost_books import (check_ok, company, head_of, make_item, play, read_stock, receive_gr, record_bill, sell,
                               setup_books)

JAR = "Glass Jar"
D = Decimal


def _jars(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_item(engine, cid, JAR, rate="5.00", method=method, lot_tracked=True)
    receive_gr(engine, cid, [{"item": JAR, "quantity": "10", "rate": "1.00", "lot": "A"}])
    receive_gr(engine, cid, [{"item": JAR, "quantity": "10", "rate": "3.00", "lot": "B"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    play(engine, cid, {"receipts": ["GR-2026-00002"], "charge": "10.00", "bill": "BILL-2026-00001"})
    return cid


def _stock_list(engine, cid, lot) -> dict[str, Decimal]:
    out = read_stock(engine, cid, item=JAR, lot=lot)
    return {a.of.split(" lot ")[1]: D(a.value) for a in out.amounts if a.what == "value"}


def _plan_values(engine, cid) -> dict[str, D]:
    """Each lot of the jars on the count plan of the warehouse: its books value."""
    play(engine, cid, {"warehouse": "Main Warehouse"}, "plan_stock_count")
    lines, lots = metadata.tables["stock_count_line"], metadata.tables["stock_lot"]
    with engine.connect() as conn:
        rows = conn.execute(select(lots.c.number, lines.c.expected_value).join(
            lots, lots.c.id == lines.c.lot_id).where(lines.c.company_id == cid)).all()
    return {number: D(value) for number, value in rows}


@pytest.mark.parametrize("method, wanted", [("fifo", {"A": D("10.00"), "B": D("40.00")}),
                                            ("moving_average", {"A": D("25.00"), "B": D("25.00")})])
def test_lots_add_up_to_the_stock_with_freight(engine, method, wanted):
    cid = _jars(engine, method)
    assert head_of(engine, cid, JAR, "Main Warehouse") == ("20", "50.00")
    shown = {}
    for lot in wanted:
        shown.update(_stock_list(engine, cid, lot))
    assert shown == wanted
    assert sum(shown.values()) == D("50.00")
    assert _plan_values(engine, cid) == wanted
    check_ok(engine, cid)


@pytest.mark.parametrize("method, wanted, left", [("fifo", {"B": D("40.00")}, "40.00"),
                                                  ("moving_average", {"B": D("25.00")}, "25.00")])
def test_lots_add_up_after_a_sale(engine, method, wanted, left):
    cid = _jars(engine, method)
    sell(engine, cid, JAR, "10", "9.00")
    assert head_of(engine, cid, JAR, "Main Warehouse") == ("10", left)
    assert _stock_list(engine, cid, "B") == wanted
    assert _stock_list(engine, cid, "A") == {}
    assert _plan_values(engine, cid) == wanted
    check_ok(engine, cid)


def test_average_cost_lots_share_the_cent_that_is_left(engine):
    """Three lots of 1 at 1.00, 1.00 and 1.01 make 3.01 in one place. By quantity each lot is worth 1.0033, so the
    parts run on in rounded totals (1.00, 2.01, 3.01) and the last lot takes the rest: 1.00, 1.01 and 1.00."""
    cid = company(engine)
    setup_books(engine, cid, method="moving_average")
    make_item(engine, cid, JAR, rate="5.00", method="moving_average", lot_tracked=True)
    for lot, rate in (("A", "1.00"), ("B", "1.00"), ("C", "1.01")):
        receive_gr(engine, cid, [{"item": JAR, "quantity": "1", "rate": rate, "lot": lot}])
    assert head_of(engine, cid, JAR, "Main Warehouse") == ("3", "3.01")
    shown = {}
    for lot in ("A", "B", "C"):
        shown.update(_stock_list(engine, cid, lot))
    assert shown == {"A": D("1.00"), "B": D("1.01"), "C": D("1.00")}
    assert sum(shown.values()) == D("3.01")
    assert _plan_values(engine, cid) == shown
    check_ok(engine, cid)
