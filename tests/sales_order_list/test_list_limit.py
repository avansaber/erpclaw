"""The list shows at most 50 rows, with the narrowing words when there are more."""
from __future__ import annotations

from erpclaw_core.common import company_ctx
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from order_books import order, stocked

RUN = LIST_CONTRACT.run


def test_fifty_one_orders_show_fifty_with_the_words(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    for n in range(51):
        order(b, qty=1, delivery="2026-11-20")
    with b.engine.connect() as conn:
        out = RUN(company_ctx(conn, company_id=b.company), ListSalesOrders())
    assert out.data["count"] == 50, out.text.splitlines()[0]
    assert len(out.data["rows"]) == 50, out.text.splitlines()[0]
    head = out.text.splitlines()[0]
    assert head == "Open sales orders: 50 (first 50 shown; ask for one customer to narrow it).", head
    assert len([ln for ln in out.text.splitlines() if "SO-2026-" in ln]) == 50, head
    assert len(out.amounts) == 50 * 5, head
