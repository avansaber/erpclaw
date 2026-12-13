"""The stock plugin's reservation and landed-cost declarations: their number series, the landed-cost
voucher type, and how its lines move."""
from __future__ import annotations

from erpclaw_core.declarations import PostingType

SERIES = ["RSV", "LC"]

VOUCHER_TYPES = ["stock_landed_cost"]

POSTING_TYPES = {
    "stock_landed_cost": PostingType(
        moves="protected", label="a landed cost", undo="reverse the landed cost",
        undo_action="reverse_landed_cost"),
}

DECLARES = {
    "series": SERIES,
    "voucher_types": VOUCHER_TYPES,
    "posting_types": POSTING_TYPES,
}
