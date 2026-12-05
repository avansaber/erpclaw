"""The on-hand service carries the promised figures: each warehouse answers what is reserved and
what is free beside what it holds, and the reservation rows join its read set."""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_stock import tables as t

from issue_reservation_books import fresh, reserve


def _on_hand(b, **fields):
    with b.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=b.company), "sales", "stock.stock_on_hand",
                            {"item": b.ids["Widget"], **fields})


def test_reserved_and_available_come_with_each_warehouse(engine):
    b = fresh(engine)
    b.warehouse("Leeds", b.stock_account("1133", "Finished Goods"))
    before = _on_hand(b)
    assert [(w["qty"], w["reserved"], w["available"]) for w in before["warehouses"]] == [
        ("100", "0", "100"), ("0", "0", "0")]
    assert [row[0] for row in before["read_set"]] == ["stock_item", "stock_head"]
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    after = _on_hand(b)
    assert [(w["qty"], w["reserved"], w["available"]) for w in after["warehouses"]] == [
        ("100", "40", "60"), ("0", "0", "0")]
    with b.engine.connect() as conn:
        rid = conn.execute(select(t.reservation.c.id).where(
            t.reservation.c.company_id == b.company,
            t.reservation.c.number == made.data["number"])).scalar_one()
    assert ["stock_reservation", rid] in after["read_set"]


def test_one_warehouse_answers_its_own_figures(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    out = _on_hand(b, warehouse=b.ids["Main Warehouse"])
    assert [(w["qty"], w["reserved"], w["available"]) for w in out["warehouses"]] == [("100", "40", "60")]
