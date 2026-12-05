"""A part return against a delivery: the card, the posting, the order stepped back, the stock back."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from sales_return_books import deliver, figures, fresh, order, returns

D = Decimal


def test_part_return_posts_cost_back_and_steps_order_back(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="6")
    note = deliver(b, number)
    card, out = returns(b, note, "Copper Wire", "2")
    assert card.status == "card", card.text
    assert figures(card)["Return"] == ["36.00"], card.card
    assert figures(card)["Total cost"] == ["36.00"], card.card
    assert sorted(a["value"] for a in card.card["amounts"] if a.get("where") == "books") == ["36.00", "36.00"]
    assert [(f["field"], f["value"]) for f in card.card["filled_in"]] == [("date", "2026-11-15")]
    assert out.data == {"number": "SR-2026-00001", "total": "36.00"}, out.text
    with b.engine.connect() as conn:
        rid = conn.execute(select(t.return_.c.id).where(
            t.return_.c.company_id == b.company, t.return_.c.number == "SR-2026-00001")).scalar_one()
        assert conn.execute(select(t.return_.c.total_cost).where(
            t.return_.c.id == rid)).scalar_one() == D("36.00")
        assert b.posting("sales_return", rid) == sorted([
            ("1131", None, D("36.00"), D("0.00")), ("5100", None, D("0.00"), D("36.00"))])
        assert b.head("Copper Wire", "Main Warehouse") == (D("96"), D("1728.00"))
        state = conn.execute(select(t.order.c.status).where(
            t.order.c.company_id == b.company, t.order.c.number == number)).scalar_one()
        assert state == "partly_delivered"
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        listed = LIST_CONTRACT.run(ctx, ListSalesOrders(customer="Hooli"))
    assert listed.data["rows"][0]["status"] == "partly_delivered", listed.text
    assert listed.data["rows"][0]["lines"] == [{
        "line": 1, "item": "Copper Wire", "ordered": "6", "delivered": "4", "invoiced": "0",
        "due": "2", "pre_move": "0"}], listed.text
    b.verify()
