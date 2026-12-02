"""The default list and its filters: open leaves out completed orders; each status filter, all, and the
customer filter with the customer name."""
from __future__ import annotations

from datetime import date

from erpclaw_core.common import company_ctx
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from order_books import deliver, invoice, order, stocked

RUN = LIST_CONTRACT.run


def _read(b, day: date | None = None, **fields):
    with b.engine.connect() as conn:
        return RUN(company_ctx(conn, company_id=b.company, business_date=day), ListSalesOrders(**fields))


def test_default_open_lists_submitted_partly_delivered_and_delivered(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    first = order(b, delivery="2026-11-20")
    second = order(b, delivery="2026-11-21")
    third = order(b, delivery="2026-11-22")
    deliver(b, second, 2)
    deliver(b, third)
    out = _read(b)
    assert out.data["count"] == 3, out.text
    assert [r["number"] for r in out.data["rows"]] == [first, second, third], out.text
    assert [r["status"] for r in out.data["rows"]] == ["submitted", "partly_delivered", "delivered"], out.text
    assert out.data["customer_name"] is None
    assert out.text.splitlines()[0] == "Open sales orders: 3."


def test_default_open_leaves_out_completed(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    done = order(b, delivery="2026-11-20")
    deliver(b, done)
    invoice(b, "Hooli", done)
    kept = order(b, delivery="2026-11-21")
    out = _read(b)
    assert out.data["count"] == 1, out.text
    assert out.data["rows"][0]["number"] == kept, out.text
    assert out.data["rows"][0]["status"] == "submitted", out.text


def test_each_status_filter_and_all(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    first = order(b, delivery="2026-11-20")
    second = order(b, delivery="2026-11-21")
    third = order(b, delivery="2026-11-22")
    fourth = order(b, delivery="2026-11-23")
    deliver(b, second, 2)
    deliver(b, third)
    deliver(b, fourth)
    invoice(b, "Hooli", fourth)
    assert [r["number"] for r in _read(b, status="submitted").data["rows"]] == [first]
    assert [r["number"] for r in _read(b, status="partly_delivered").data["rows"]] == [second]
    assert [r["number"] for r in _read(b, status="delivered").data["rows"]] == [third]
    done = _read(b, status="completed")
    assert [r["number"] for r in done.data["rows"]] == [fourth], done.text
    assert done.data["rows"][0]["status"] == "completed", done.text
    everything = _read(b, status="all")
    assert [r["number"] for r in everything.data["rows"]] == [first, second, third, fourth], everything.text
    assert everything.data["count"] == 4, everything.text
    cancelled = _read(b, status="cancelled")
    assert cancelled.data["count"] == 0 and cancelled.data["rows"] == [], cancelled.text
    assert cancelled.text == "Cancelled sales orders: none.", cancelled.text


def test_customer_filter_names_the_customer(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    b.customer("Initech")
    wanted = order(b, customer="Hooli", delivery="2026-11-20")
    order(b, customer="Initech", delivery="2026-11-21")
    out = _read(b, customer="Hooli")
    assert out.data["count"] == 1, out.text
    assert out.data["rows"][0]["number"] == wanted, out.text
    assert out.data["customer_name"] == "Hooli", out.text
    assert out.text.splitlines()[0] == "Open sales orders for Hooli: 1.", out.text


def test_customer_filter_matches_part_of_a_name(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    order(b, customer="Hooli", delivery="2026-11-20")
    b.customer("Wayne Enterprises")
    wanted = order(b, customer="Wayne Enterprises", delivery="2026-11-21")
    out = _read(b, customer="Wayne")
    assert [r["number"] for r in out.data["rows"]] == [wanted], out.text
    assert out.data["customer_name"] == "Wayne Enterprises", out.text
    assert out.data["count"] == 1, out.text


def test_none_found(engine, monkeypatch):
    b = stocked(engine, monkeypatch)
    out = _read(b)
    assert out.text == "Open sales orders: none.", out.text
    assert out.data["count"] == 0 and out.data["rows"] == [], out.text
    assert out.data["customer_name"] is None, out.text
    assert out.amounts == [], out.text
