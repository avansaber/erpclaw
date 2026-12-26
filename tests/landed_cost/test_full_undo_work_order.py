"""A work order with an early and a late freight. The early one (on the parts before the completion) is in the cost
of what the order made, so its undo waits for the cancel of the completion; the late one (on the product after
it) undoes at once. Then the order cancels, and the early freight undoes: every account as without freight.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal

from landed_cost_books import check_ok, company, head_of, make_item, play, propose, receive_gr, record_bill, setup_books
from landed_cost_reversal_books import balance

MAIN = "Main Warehouse"


def _freight(engine, cid, receipt: str, charge: str, bill: str) -> None:
    record_bill(engine, cid, [{"account": "6010", "amount": charge}])
    play(engine, cid, {"receipts": [receipt], "charge": charge, "bill": bill})


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_a_work_order_with_an_early_and_a_late_freight(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_item(engine, cid, "Box", rate="50.00", method=method)
    play(engine, cid, {"finished_item": "Box", "warehouse": MAIN, "lines": [{"component": "Widget", "qty": "1"}]},
         "mfg_bom_save")
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "5.00"}])[1].data["number"]
    _freight(engine, cid, receipt, "4.00", "BILL-2026-00001")  # early: on the Widget
    order = play(engine, cid, {"item": "Box", "quantity": "2"}, "create_work_order")[1].data["number"]
    assert order == "WO-2026-00001"
    play(engine, cid, {"order": order}, "release_work_order")
    play(engine, cid, {"order": order, "good": "2"}, "complete_work_order")
    _freight(engine, cid, receipt, "2.00", "BILL-2026-00002")  # late: on each Box
    assert head_of(engine, cid, "Box", MAIN) == ("2", "16.00")

    with pytest.raises(Refusal) as caught:
        propose(engine, cid, {"landed_cost": "LC-2026-00001"}, "reverse_landed_cost")

    assert caught.value.code == "landed_cost_in_product", caught.value.message
    assert caught.value.message == ("LC-2026-00001 is in the cost of 2 Box from WO-2026-00001. "
                                    "Cancel the completion of WO-2026-00001 first.")

    play(engine, cid, {"landed_cost": "LC-2026-00002"}, "reverse_landed_cost")
    assert head_of(engine, cid, "Box", MAIN) == ("2", "14.00")
    play(engine, cid, {"order": order}, "cancel_work_order")
    assert head_of(engine, cid, "Widget", MAIN) == ("2", "14.00")
    play(engine, cid, {"landed_cost": "LC-2026-00001"}, "reverse_landed_cost")

    assert head_of(engine, cid, "Widget", MAIN) == ("2", "10.00")
    assert head_of(engine, cid, "Box", MAIN) == ("0", "0.00")
    assert balance(engine, cid, "1300") == "10.00"
    assert balance(engine, cid, "6010") == "6.00"  # the two bills, as if no freight was ever spread
    assert Decimal(balance(engine, cid, "5100")) == 0
    check_ok(engine, cid)
