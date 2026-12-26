"""The full undo of a freight that came after a build, when a product was taken apart since: the money that the
take-apart gave the parts comes back from the parts, never from cost of goods, and each part gives back only what
the take-apart gave it above what it would have given it without the freight.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal

from landed_cost_books import (check_ok, company, head_of, make_item, play, propose, receive_gr, record_bill,
                               setup_books)
from landed_cost_reversal_books import balance

BACK = {"landed_cost": "LC-2026-00001"}
MAIN = "Main Warehouse"


def _kit(engine, cid, method: str, parts: list[str]) -> None:
    make_item(engine, cid, "Box", rate="50.00", method=method)
    play(engine, cid, {"finished_item": "Box", "warehouse": MAIN,
                       "lines": [{"component": part, "qty": "1"} for part in parts]}, "mfg_bom_save")


def _freight(engine, cid, receipt: str, charge: str) -> None:
    record_bill(engine, cid, [{"account": "6010", "amount": charge}])
    play(engine, cid, {"receipts": [receipt], "charge": charge, "bill": "BILL-2026-00001"})


def _boxes_with_freight(engine, cid, method: str) -> None:
    """2 Widget at 5.00 made into 2 Box, then a freight of 4.00 on the delivery (2.00 on each Box), then 1 Box
    taken apart. Under FIFO the Widget comes back at 7.00, with the freight of its Box; under moving average it
    comes back at the cost the build gave each Box, 5.00, and the freight stays in Box."""
    setup_books(engine, cid, method=method)
    _kit(engine, cid, method, ["Widget"])
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "5.00"}])[1].data["number"]
    play(engine, cid, {"item": "Box", "quantity": "2"}, "build_kit")
    _freight(engine, cid, receipt, "4.00")
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "1"}, "unbuild_kit")
    if method == "fifo":
        assert head_of(engine, cid, "Widget", MAIN) == ("1", "7.00")
        assert head_of(engine, cid, "Box", MAIN) == ("1", "7.00")
    else:
        assert head_of(engine, cid, "Widget", MAIN) == ("1", "5.00")
        assert head_of(engine, cid, "Box", MAIN) == ("1", "9.00")


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_freight_that_a_take_apart_gave_back_to_the_part_comes_back_from_the_part(engine, method):
    cid = company(engine)
    _boxes_with_freight(engine, cid, method)

    out = play(engine, cid, BACK, "reverse_landed_cost")[1]

    if method == "fifo":
        assert out.text == ("Reversed LC-2026-00001: back to freight 4.00 USD: 2.00 from Box in Main Warehouse, "
                            "2.00 from Main Warehouse.")
    else:
        assert out.text == "Reversed LC-2026-00001: back to freight 4.00 USD: 4.00 from Box in Main Warehouse."
    assert head_of(engine, cid, "Widget", MAIN) == ("1", "5.00")
    assert head_of(engine, cid, "Box", MAIN) == ("1", "5.00")
    assert Decimal(balance(engine, cid, "5100")) == 0
    assert balance(engine, cid, "6010") == "4.00"
    check_ok(engine, cid)


def test_freight_that_a_take_apart_gave_back_and_a_new_build_used_waits_for_that_build(engine):
    cid = company(engine)
    _boxes_with_freight(engine, cid, "fifo")
    play(engine, cid, {"item": "Box", "quantity": "1"}, "build_kit")  # the Widget at 7.00 goes into a new Box

    with pytest.raises(Refusal) as caught:
        propose(engine, cid, BACK, "reverse_landed_cost")

    assert caught.value.code == "landed_cost_in_product", caught.value.message
    assert caught.value.message == ("LC-2026-00001 is in the cost of 1 Box from KB-2026-00003. "
                                    "Take KB-2026-00003 apart first.")


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_a_take_apart_gives_each_part_back_only_the_freight_it_gave_it(engine, method):
    # Widget 2 at 2.00 and Bolt 2 at 3.00 made into 2 Box (5.00 each), then a freight of 4.00 on the delivery
    # (on each Box). The take-apart gives each part at most its own cost, so Widget comes back at 4.00 and Bolt,
    # the last part, at 10.00 with all the freight. The undo takes it out of Bolt alone.
    cid = company(engine)
    setup_books(engine, cid, method=method)
    make_item(engine, cid, "Bolt", rate="30.00", method=method)
    _kit(engine, cid, method, ["Widget", "Bolt"])
    receipt = receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "2.00"},
                                       {"item": "Bolt", "quantity": "2", "rate": "3.00"}])[1].data["number"]
    play(engine, cid, {"item": "Box", "quantity": "2"}, "build_kit")
    _freight(engine, cid, receipt, "4.00")
    play(engine, cid, {"build": "KB-2026-00001", "quantity": "2"}, "unbuild_kit")
    assert head_of(engine, cid, "Widget", MAIN) == ("2", "4.00")
    assert head_of(engine, cid, "Bolt", MAIN) == ("2", "10.00")

    play(engine, cid, BACK, "reverse_landed_cost")

    assert head_of(engine, cid, "Widget", MAIN) == ("2", "4.00")
    assert head_of(engine, cid, "Bolt", MAIN) == ("2", "6.00")
    assert head_of(engine, cid, "Box", MAIN) == ("0", "0.00")
    assert Decimal(balance(engine, cid, "5100")) == 0
    check_ok(engine, cid)
