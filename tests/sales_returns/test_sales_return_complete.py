"""A part return, then the rest ships and the order invoices to completion."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t
from erpclaw_sales.order_list import LIST_CONTRACT, ListSalesOrders

from sales_return_books import deliver, fresh, order, returns

D = Decimal


def test_return_then_rest_delivered_and_invoiced_completes(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, customer="Wayne Enterprises", item="Motor Housing Unit", qty="4")
    first = deliver(b, number)
    _, back = returns(b, first, "Motor Housing Unit", "1")
    assert back.data["total"] == "66.00", back.text
    second = deliver(b, number, "Motor Housing Unit", "1")
    assert second == "DN-2026-00002", second
    _, invoiced = b.run("create_invoice", customer="Wayne Enterprises", order=number)
    assert invoiced.status == "committed", invoiced.text
    assert invoiced.data["total"] == "480.00", invoiced.text
    with b.engine.connect() as conn:
        iid = conn.execute(select(t.invoice.c.id).where(
            t.invoice.c.company_id == b.company, t.invoice.c.number == invoiced.data["number"])).scalar_one()
        assert b.posting("sales_invoice", iid) == sorted([
            ("1200", "Wayne Enterprises", D("480.00"), D("0.00")),
            ("4100", None, D("0.00"), D("480.00"))])
        ctx = company_ctx(conn, company_id=b.company, business_date=date(2026, 11, 15))
        listed = LIST_CONTRACT.run(ctx, ListSalesOrders(status="completed"))
    assert listed.data["count"] == 1, listed.text
    assert listed.data["rows"][0]["lines"] == [{
        "line": 1, "item": "Motor Housing Unit", "ordered": "4", "delivered": "4", "invoiced": "4",
        "due": "0", "pre_move": "0"}], listed.text
    b.verify()
