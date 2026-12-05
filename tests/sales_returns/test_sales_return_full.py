"""A full return against a delivery: the whole cost back, the stock whole again, the order submitted
again and then cancelled."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from sales_return_books import deliver, figures, fresh, order, returns

D = Decimal


def test_full_return_posts_all_back_and_order_cancels(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, customer="Initech", item="Circuit Board", qty="4")
    note = deliver(b, number)
    card, out = returns(b, note, everything=True)
    assert card.status == "card", card.text
    assert figures(card)["Return"] == ["120.00"], card.card
    assert figures(card)["Total cost"] == ["120.00"], card.card
    assert out.data == {"number": "SR-2026-00001", "total": "120.00"}, out.text
    with b.engine.connect() as conn:
        rid = conn.execute(select(t.return_.c.id).where(
            t.return_.c.company_id == b.company, t.return_.c.number == "SR-2026-00001")).scalar_one()
        assert b.posting("sales_return", rid) == sorted([
            ("1131", None, D("120.00"), D("0.00")), ("5100", None, D("0.00"), D("120.00"))])
        assert b.head("Circuit Board", "Main Warehouse") == (D("100"), D("3000.00"))
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        listed = LIST_CONTRACT.run(ctx, ListSalesOrders(customer="Initech"))
    assert listed.data["rows"][0]["status"] == "submitted", listed.text
    assert listed.data["rows"][0]["lines"][0]["delivered"] == "0", listed.text
    assert listed.data["rows"][0]["lines"][0]["due"] == "4", listed.text
    _, cancelled = b.run("cancel_sales_order", order=number)
    assert cancelled.status == "committed", cancelled.text
    assert cancelled.data == {"number": number, "status": "cancelled"}, cancelled.text
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        listed = LIST_CONTRACT.run(ctx, ListSalesOrders(customer="Initech", status="cancelled"))
    assert listed.data["count"] == 1 and listed.data["rows"][0]["status"] == "cancelled", listed.text
    b.verify()
