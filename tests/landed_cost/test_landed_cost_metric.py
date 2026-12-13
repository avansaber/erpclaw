"""The stock-on-hand metric counts a landed cost's value, and its reversal takes it back out."""
from __future__ import annotations

import pytest

from erpclaw_core import door

from landed_cost_books import company, play
from landed_cost_reversal_books import BACK, spread


@pytest.mark.parametrize("method", ["moving_average", "fifo"])
def test_stock_on_hand_metric_counts_the_landed_cost(engine, method):
    cid = company(engine)
    spread(engine, cid, method)
    owner = door.person(engine)
    args = {"metric": "stock_on_hand", "item": "Widget"}
    read = door.act(engine, "get_metric", args, owner)
    assert read["data"]["value"] == "108.00", read
    play(engine, cid, BACK, "reverse_landed_cost")
    read = door.act(engine, "get_metric", args, owner)
    assert read["data"]["value"] == "72.00", read
