"""What the books allow after the full undo of a freight: goods go back to the supplier and products are taken
apart at the cost they had without the freight. The entry that took the freight back moves no goods, so it is no
return against the delivery or the build it went against.
"""
from __future__ import annotations

import pytest

from landed_cost_books import (SUPPLIER, check_ok, company, head_of, make_item, play, record_bill, sell, setup_books)
from landed_cost_reversal_books import balance

BACK = {"landed_cost": "LC-2026-00001"}
MAIN = "Main Warehouse"


def _deliver(engine, cid, qty: str, rate: str) -> str:
    order = play(engine, cid, {"supplier": SUPPLIER, "delivery_date": "2026-10-30",
                               "lines": [{"item": "Widget", "quantity": qty, "rate": rate}]},
                 "create_purchase_order")[1].data["number"]
    return play(engine, cid, {"order": order, "warehouse": MAIN, "lines": [{"item": "Widget", "received": qty}]},
                "receive_purchase_order")[1].data["number"]


def _freight(engine, cid, receipt: str, charge: str) -> None:
    record_bill(engine, cid, [{"account": "6010", "amount": charge}])
    play(engine, cid, {"receipts": [receipt], "charge": charge, "bill": "BILL-2026-00001"})


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_goods_go_back_to_the_supplier_after_the_full_undo(engine, method):
    # 10 at 2.00 and a freight of 10.00, 4 sold; the undo cuts 6.00 off the delivery. 2 go back to the supplier at
    # 2.00 each, as without the freight.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receipt = _deliver(engine, cid, "10", "2.00")
    _freight(engine, cid, receipt, "10.00")
    sell(engine, cid, "Widget", "4", "5.00")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, "Widget", MAIN) == ("6", "12.00")

    play(engine, cid, {"receipt": receipt, "lines": [{"line": 1, "quantity": "2"}]}, "return_to_supplier")

    assert head_of(engine, cid, "Widget", MAIN) == ("4", "8.00")
    assert balance(engine, cid, "1300") == "8.00"
    play(engine, cid, {"receipt": receipt, "lines": [{"line": 1, "quantity": "4"}]}, "return_to_supplier")
    assert head_of(engine, cid, "Widget", MAIN) == ("0", "0.00")
    assert balance(engine, cid, "1300") == "0.00"
    check_ok(engine, cid)


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_a_product_is_taken_apart_after_the_full_undo(engine, method):
    # 2 Box of 1 Widget at 5.00 each, a freight of 4.00 on them (2.00 each), 1 Box sold; the undo cuts 2.00 off the
    # build. The other Box is taken apart: the Widget comes back at 5.00.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_item(engine, cid, "Box", rate="50.00", method=method)
    play(engine, cid, {"finished_item": "Box", "warehouse": MAIN, "lines": [{"component": "Widget", "qty": "1"}]},
         "mfg_bom_save")
    receipt = _deliver(engine, cid, "2", "5.00")
    play(engine, cid, {"item": "Box", "quantity": "2"}, "build_kit")
    _freight(engine, cid, receipt, "4.00")
    sell(engine, cid, "Box", "1", "20.00")
    play(engine, cid, BACK, "reverse_landed_cost")
    assert head_of(engine, cid, "Box", MAIN) == ("1", "5.00")

    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")

    assert head_of(engine, cid, "Box", MAIN) == ("0", "0.00")
    assert head_of(engine, cid, "Widget", MAIN) == ("1", "5.00")
    assert balance(engine, cid, "1300") == "5.00"
    check_ok(engine, cid)
