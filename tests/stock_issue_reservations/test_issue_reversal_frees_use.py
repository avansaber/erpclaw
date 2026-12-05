"""A reversed issue frees its use: the goods come back, the reservation's open rest returns, and no
use row is touched, since a use counts only while its entry stands."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_sales import tables as sales_t
from erpclaw_stock import reservations as rsv
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t
from erpclaw_stock.service import Trusted

from issue_reservation_books import fresh, ordered, reserve

D = Decimal


def test_reversing_the_delivery_frees_the_use(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    number = made.data["number"]
    order = ordered(b, [{"item": "Widget", "quantity": "40"}])
    _, sent = b.run("deliver_order", order=order,
                    items=[{"item": "Widget", "quantity": "40", "reservation": number}])
    assert sent.status == "committed", sent.text
    with b.engine.connect() as conn:
        uses = conn.execute(select(t.reservation_use.c.qty).where(
            t.reservation_use.c.company_id == b.company)).all()
        did = conn.execute(select(sales_t.delivery.c.id).where(
            sales_t.delivery.c.company_id == b.company,
            sales_t.delivery.c.number == sent.data["number"])).scalar_one()
        posting = conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == b.company, m.posting.c.voucher_type == "sales_delivery",
            m.posting.c.voucher_id == did)).scalar_one()
    assert [u.qty for u in uses] == [D("40")]
    trusted = Trusted("the issue-rule tests' delivery reversal")
    with b.engine.begin() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        stock.reverse_movements(ctx, "sales_delivery", did, ctx.today, "sales_delivery_reversal",
                                f"rv-{new_id()[:8]}", trusted=trusted)
        ledger.reverse(ctx, posting, ctx.today)
        trusted.verify(ctx)
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        found = rsv.free_quantity(ctx, b.ids["Widget"])["warehouses"][0]
        uses = conn.execute(select(t.reservation_use.c.qty).where(
            t.reservation_use.c.company_id == b.company)).all()
    assert (str(found["on_hand"]), str(found["reserved"]), str(found["free"])) == ("100", "40", "60")
    assert [u.qty for u in uses] == [D("40")]  # the row stands; the reversed entry no longer counts it
    b.verify()
