"""The stock plugin's reservation and landed-cost declarations: their number series, the landed-cost
voucher types (the landed cost, and the part of its undo that moves money between the stock accounts and cost of
goods), and how their lines move."""
from __future__ import annotations

from erpclaw_core.declarations import PostingType

SERIES = ["RSV", "LC"]

VOUCHER_TYPES = ["stock_landed_cost", "stock_landed_cost_moved"]

POSTING_TYPES = {
    "stock_landed_cost": PostingType(
        moves="protected", label="a landed cost", undo="reverse the landed cost",
        undo_action="reverse_landed_cost"),
    # the undo of a landed cost whose goods moved on: the stock accounts against cost of goods. It has no undo of
    # its own; the landed cost is already undone.
    "stock_landed_cost_moved": PostingType(
        moves="protected", label="part of the undo of a landed cost, which is already undone",
        undo="add the freight again with the right bill"),
}

DECLARES = {
    "series": SERIES,
    "voucher_types": VOUCHER_TYPES,
    "posting_types": POSTING_TYPES,
}
