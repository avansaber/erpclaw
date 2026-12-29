"""The words of the stock list tool."""
from __future__ import annotations

from erpclaw_stock.stock_views import LIST_STOCK


def test_the_tool_says_that_value_and_cost_hold_the_freight():
    words = LIST_STOCK.tool_schema()["function"]["description"]
    assert ("The value and the cost of one hold the freight and other costs that were added to the goods."
            in words)
