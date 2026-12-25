"""A freight finds its goods the same way each time: the takes of an issue in the order they were taken (oldest
group first), a take-apart takes the kits of its own build first, the parts that a take-apart gives back hold the
mix of the kits it took, and parts taken back out of a kit with freight in it never join a cost group. A count
that finds goods while a freight is in keeps them at the cost of that day after the small undo.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from landed_cost_books import (TODAY, check_ok, company, extra_stock_account, figures, head_of, make_item, make_warehouse,
                               play, propose, receive_gr, record_bill, sell, setup_books)
from landed_cost_reversal_books import balance

BILL1 = "BILL-2026-00001"
ITEMS = ("Widget", "Gizmo", "Nut", "Bolt", "Washer", "Spring")


def _box(engine, cid, method: str, parts: list[tuple[str, str]]) -> None:
    make_item(engine, cid, "Box", rate="50.00", method=method)
    play(engine, cid, {"finished_item": "Box", "warehouse": "Main Warehouse",
                       "lines": [{"component": item, "qty": qty} for item, qty in parts]}, "mfg_bom_save")


def test_one_move_of_two_deliveries_hands_them_on_oldest_first(engine):
    # Two deliveries of six items at two prices, all moved in one move, then half of each counted out at the far
    # store: what left there is the first delivery, so its freight goes to cost of goods, line by line.
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    for item in ITEMS[2:]:
        make_item(engine, cid, item, rate="9.00", method="fifo")
    make_warehouse(engine, cid, "Far Store", extra_stock_account(engine, cid, "1310", "Far Stock"))
    first = receive_gr(engine, cid, [{"item": item, "quantity": "5", "rate": "2.00"} for item in ITEMS])
    receive_gr(engine, cid, [{"item": item, "quantity": "5", "rate": "3.00"} for item in ITEMS])
    play(engine, cid, {"source": "Main Warehouse", "target": "Far Store",
                       "lines": [{"item": item, "quantity": "10"} for item in ITEMS]}, "move_stock")
    play(engine, cid, {"lines": [{"item": item, "warehouse": "Far Store", "counted": "5"} for item in ITEMS]},
         "record_stock_count")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    receipt = first[1].data["number"]

    card = propose(engine, cid, {"receipts": [receipt], "charge": "60.00", "bill": BILL1})

    assert card.status == "card", card.text
    for n, item in enumerate(ITEMS, 1):
        assert figures(card, f"{item} ({receipt} line {n})") == ["5", "0", "10.00", "0.00", "10.00"], item
    assert figures(card, "To stock") == ["0.00"]
    assert figures(card, "To cost of goods") == ["60.00"]


def test_a_take_apart_takes_the_kits_of_its_own_build_first(engine):
    # Average cost: a kit that a count found comes first in the queue, but the take-apart takes its own build's kit,
    # so the parts of the delivery come back and are sold: nothing of the delivery is held.
    cid = company(engine)
    setup_books(engine, cid, method="moving_average")
    _box(engine, cid, "moving_average", [("Widget", "2")])
    play(engine, cid, {"lines": [{"item": "Box", "warehouse": "Main Warehouse", "counted": "1", "rate": "5.00"}]},
         "record_stock_count")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "2.00"}])[1].data["number"]
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")
    sell(engine, cid, "Widget", "2", "9.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])

    card = propose(engine, cid, {"receipts": [receipt], "charge": "10.00", "bill": BILL1})

    assert figures(card, f"Widget ({receipt} line 1)") == ["2", "0", "10.00", "0.00", "10.00"]
    assert not [name for name, _ in card.card["lines"] if "Box in" in name]


def test_parts_a_take_apart_gives_back_hold_the_mix_of_the_kit(engine):
    # One Widget of each of two deliveries in one Box; that Box is taken apart and one Widget is sold: half of each
    # delivery is held, so half of the first delivery's freight goes to stock.
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    _box(engine, cid, "fifo", [("Widget", "2")])
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "2.00"}])[1].data["number"]
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "4.00"}])
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")
    sell(engine, cid, "Widget", "1", "9.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    stock_before = balance(engine, cid, "1300")

    card = propose(engine, cid, {"receipts": [receipt], "charge": "10.00", "bill": BILL1})

    assert figures(card, f"Widget ({receipt} line 1)") == ["1", "0.5", "10.00", "5.00", "5.00"]
    play(engine, cid, {"receipts": [receipt], "charge": "10.00", "bill": BILL1})
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("1", "8.00")
    assert balance(engine, cid, "1300") == f"{float(stock_before) + 5:.2f}"
    check_ok(engine, cid)


def _groups(engine, cid, item: str) -> list[tuple[str, str]]:
    """The open FIFO groups of the item in Main Warehouse, oldest first: quantity and value as text."""
    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_core.money import fmt, fmt_qty
    from erpclaw_stock import service as s

    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        item_id = conn.execute(select(m.item.c.id).where(m.item.c.company_id == cid,
                                                         m.item.c.name == item)).scalar_one()
        wh = next(w["id"] for w in s.warehouses(ctx) if w["name"] == "Main Warehouse")
        return [(fmt_qty(g.qty), fmt(g.value, ctx.currency)) for g in s.fifo_groups(ctx, item_id, wh) if g.qty > 0]


def test_a_part_taken_back_out_of_a_kit_with_freight_never_joins_a_group(engine):
    # The freight of the Widget lies in a Box; a take-apart brings the Gizmo back too. A new Gizmo delivery at
    # the price of the Gizmo that came back keeps its own cost group.
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    _box(engine, cid, "fifo", [("Widget", "1"), ("Gizmo", "1")])
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "10.00"}])[1].data["number"]
    receive_gr(engine, cid, [{"item": "Gizmo", "quantity": "1", "rate": "10.00"}])
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")
    record_bill(engine, cid, [{"account": "6010", "amount": "5.00"}])
    play(engine, cid, {"receipts": [receipt], "charge": "5.00", "bill": BILL1})
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")
    qty, value = head_of(engine, cid, "Gizmo", "Main Warehouse")
    assert qty == "1"

    receive_gr(engine, cid, [{"item": "Gizmo", "quantity": "1", "rate": value}], day=TODAY)

    assert _groups(engine, cid, "Gizmo") == [("1", value), ("1", value)]
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_goods_a_count_finds_while_a_freight_is_in_keep_that_cost_after_the_small_undo(engine, method):
    # 10 at 2.00 and a freight of 5.00: 2.50 a unit. A count finds 2 more at 2.50. The small undo takes the 5.00
    # back out of the delivery, and the 2 found keep the cost of their day: 12 units at 25.00.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])[1].data["number"]
    record_bill(engine, cid, [{"account": "6010", "amount": "5.00"}])
    play(engine, cid, {"receipts": [receipt], "charge": "5.00", "bill": BILL1})
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "25.00")
    play(engine, cid, {"lines": [{"item": "Widget", "warehouse": "Main Warehouse", "counted": "12"}]},
         "record_stock_count")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("12", "30.00")

    play(engine, cid, {"landed_cost": "LC-2026-00001"}, "reverse_landed_cost")

    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("12", "25.00")
    assert balance(engine, cid, "6010") == "5.00"
    check_ok(engine, cid)
