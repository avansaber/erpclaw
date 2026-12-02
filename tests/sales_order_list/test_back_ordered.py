"""The back-ordered filter: before, on and after the delivery date; the whole order comes back with all its
lines; completed orders never show."""
from __future__ import annotations

from datetime import date

from erpclaw_core.common import company_ctx
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from order_books import deliver, invoice, order, stocked

RUN = LIST_CONTRACT.run


def _read(b, day: date | None = None, **fields):
    with b.engine.connect() as conn:
        return RUN(company_ctx(conn, company_id=b.company, business_date=day), ListSalesOrders(**fields))


def test_back_ordered_before_on_and_after_the_delivery_date(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=70, delivery="2026-11-16")
    deliver(b, number, 60)
    assert _read(b, date(2026, 11, 15), back_ordered=True).data["count"] == 0
    assert _read(b, date(2026, 11, 16), back_ordered=True).data["count"] == 0
    out = _read(b, date(2026, 11, 17), back_ordered=True)
    assert out.data["count"] == 1, out.text
    (row,) = out.data["rows"]
    assert row["number"] == number and row["status"] == "partly_delivered", out.text
    assert row["lines"] == [{"line": 1, "item": "Copper Wire", "ordered": "70", "delivered": "60",
                             "invoiced": "0", "due": "10", "pre_move": "0"}], out.text
    assert [(a.what, a.value) for a in out.amounts] == [
        ("total", "1960.00"), ("ordered", "70"), ("delivered", "60"), ("invoiced", "0"),
        ("due", "10")], out.text


def test_back_ordered_returns_the_whole_order_with_all_lines(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    b.item("Circuit Board", "45.00")
    b.receive("Circuit Board", "Main Warehouse", "100", "30.00", date(2026, 1, 1))
    _, made = b.run("create_sales_order", customer="Hooli",
                    items=[{"item": "Copper Wire", "quantity": 4}, {"item": "Circuit Board", "quantity": 3}],
                    delivery_date="2026-11-16")
    assert made.status == "committed", made.text
    number = made.data["number"]
    deliver(b, number, 4)
    out = _read(b, date(2026, 11, 17), back_ordered=True)
    assert out.data["count"] == 1, out.text
    (row,) = out.data["rows"]
    assert [ln["line"] for ln in row["lines"]] == [1, 2], out.text
    assert [ln["due"] for ln in row["lines"]] == ["0", "3"], out.text
    assert out.text.count("line 1 Copper Wire:") == 1 and out.text.count("line 2 Circuit Board:") == 1, out.text


def test_back_ordered_leaves_out_completed_orders(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    number = order(b, qty=2, delivery="2026-11-16")
    deliver(b, number)
    invoice(b, "Hooli", number)
    out = _read(b, date(2026, 11, 17), back_ordered=True)
    assert out.data["count"] == 0 and out.data["rows"] == [], out.text
    assert out.text == "Open sales orders: none.", out.text


def test_back_ordered_combines_with_the_status_filter(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    first = order(b, qty=6, delivery="2026-11-16")
    second = order(b, qty=6, delivery="2026-11-16")
    deliver(b, second, 2)
    late = _read(b, date(2026, 11, 17), back_ordered=True)
    assert [r["number"] for r in late.data["rows"]] == [first, second], late.text
    only_part = _read(b, date(2026, 11, 17), back_ordered=True, status="partly_delivered")
    assert [r["number"] for r in only_part.data["rows"]] == [second], only_part.text
    none_done = _read(b, date(2026, 11, 17), back_ordered=True, status="completed")
    assert none_done.data["count"] == 0, none_done.text
