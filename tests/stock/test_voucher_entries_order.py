"""The entries of a voucher come in a fixed order, whatever order the database returns them in: by line number,
then item, warehouse and sequence. The rows come from a stand-in connection that hands them back shuffled."""
from __future__ import annotations

import random
from types import SimpleNamespace

from erpclaw_stock import service as stock

ROWS = [
    {"id": "e3", "line_no": 2, "item_id": "item-a", "warehouse_id": "wh-1", "seq": 7},
    {"id": "e1", "line_no": 1, "item_id": "item-b", "warehouse_id": "wh-2", "seq": 4},
    {"id": "e2", "line_no": 1, "item_id": "item-b", "warehouse_id": "wh-1", "seq": 9},
    {"id": "e0", "line_no": 1, "item_id": "item-a", "warehouse_id": "wh-3", "seq": 2},
    {"id": "e4", "line_no": 2, "item_id": "item-a", "warehouse_id": "wh-1", "seq": 8},
]
WANTED = ["e0", "e2", "e1", "e3", "e4"]


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return iter(self._rows)


class _Conn:
    """Answers any select with the rows in the order it was given."""

    def __init__(self, rows):
        self._rows = rows

    def execute(self, statement):
        return _Rows(self._rows)


def _ids(rows) -> list[str]:
    ctx = SimpleNamespace(company_id="co-1", conn=_Conn(rows))
    return [r["id"] for r in stock._voucher_entries(ctx, "goods_received", "v-1")]


def test_the_entries_of_a_voucher_come_by_line_item_warehouse_and_sequence():
    assert _ids(ROWS) == WANTED
    assert _ids(list(reversed(ROWS))) == WANTED
    for seed in range(5):
        shuffled = list(ROWS)
        random.Random(seed).shuffle(shuffled)
        assert _ids(shuffled) == WANTED
