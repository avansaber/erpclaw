"""One live landed cost a receipt line, through the database: the receipt key holds the line's round.

A second line on the same receipt entry in the same round is refused by the key; after a reversal row, a
line of the next round is taken. A landed cost is reversed once, and its reversal row never changes.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import delete, update

from erpclaw_core.common import new_id
from erpclaw_stock import tables as t

from test_reserve_landed_tables import AT, DAY, books, entry_row, freight, landed_row, refused  # noqa: F401


def _line(books, voucher, entry, **over):
    row = {"id": new_id(), "company_id": books.company, "landed_cost_id": voucher["id"], "line_no": 1,
           "receipt_entry_id": entry["id"], "item_id": books.sym("@item:wire"),
           "warehouse_id": books.sym("@wh:main"), "currency": "USD", "received_qty": "10",
           "on_hand_qty": "6", "share": Decimal("60.00"), "on_hand_share": Decimal("36.00"),
           "sold_share": Decimal("24.00")}
    row.update(over)
    return row


def _mark(books, voucher):
    return {"id": new_id(), "company_id": books.company, "landed_cost_id": voucher["id"], "posting_date": DAY,
            "operation_key": new_id(), "created_by": "owner", "created_at": AT}


def test_a_receipt_line_takes_a_new_round_after_a_reversal(books, freight):
    with books.engine.begin() as conn:
        first, second = landed_row(books, freight), landed_row(books, freight, "LC-2026-00002")
        conn.execute(t.landed_cost.insert().values(**first))
        conn.execute(t.landed_cost.insert().values(**second))
        entry = entry_row(books, seq=1)
        conn.execute(t.entry.insert().values(**entry))
        conn.execute(t.landed_cost_line.insert().values(**_line(books, first, entry)))
        refused(conn, t.landed_cost_line.insert().values(**_line(books, second, entry)),
                "uq_stock_landed_cost_line_receipt_entry")
        refused(conn, t.landed_cost_line.insert().values(**_line(books, second, entry, round=0)),
                "uq_stock_landed_cost_line_receipt_entry")
        mark = _mark(books, first)
        conn.execute(t.landed_cost_reversal.insert().values(**mark))
        conn.execute(t.landed_cost_line.insert().values(**_line(books, second, entry, round=1)))
        refused(conn, t.landed_cost_reversal.insert().values(**_mark(books, first)),
                "uq_stock_landed_cost_reversal_landed_cost")
        refused(conn, t.landed_cost_reversal.insert().values(
            **{**_mark(books, second), "operation_key": mark["operation_key"]}),
                "uq_stock_landed_cost_reversal_operation_key")


@pytest.mark.postgres_only("database triggers")
def test_a_reversal_row_never_changes(books, freight):
    with books.engine.begin() as conn:
        voucher = landed_row(books, freight)
        conn.execute(t.landed_cost.insert().values(**voucher))
        mark = _mark(books, voucher)
        conn.execute(t.landed_cost_reversal.insert().values(**mark))
        rev = t.landed_cost_reversal
        with pytest.raises(Exception):
            with conn.begin_nested():
                conn.execute(update(rev).where(rev.c.id == mark["id"]).values(created_by="someone"))
        with pytest.raises(Exception):
            with conn.begin_nested():
                conn.execute(delete(rev).where(rev.c.id == mark["id"]))
