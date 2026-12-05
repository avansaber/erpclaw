"""The free-stock check belongs to the issue services only. A write-off and a count record what happened to
the goods, so they take reserved stock without the `short_available` refusal; the reservation keeps its rest
and the free figure never shows below zero."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service

from issue_reservation_books import fresh, reserve

D = Decimal


def _free(b) -> list[tuple[str, str, str]]:
    with b.engine.connect() as conn:
        out = call_service(company_ctx(conn, company_id=b.company), "sales", "stock.free_quantity",
                           {"item": b.ids["Widget"]})
    return [(w["on_hand"], w["reserved"], w["free"]) for w in out["warehouses"]]


def test_a_write_off_of_promised_stock_is_not_refused(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="60", purpose="Job 12")
    assert made.status == "committed", made.text
    card, out = b.run("write_off_stock", item="Widget", quantity="70", reason="water damage")
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    assert b.head("Widget", "Main Warehouse") == (D("30"), D("360.00"))
    assert _free(b) == [("30", "60", "0")]
    b.verify()


def test_a_count_below_the_promised_stock_is_not_refused(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="60", purpose="Job 12")
    assert made.status == "committed", made.text
    card, out = b.run("record_stock_count", lines=[{"item": "Widget", "counted": "20"}])
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    assert b.head("Widget", "Main Warehouse")[0] == D("20")
    assert _free(b) == [("20", "60", "0")]
