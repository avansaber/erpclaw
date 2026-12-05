"""A delivery that names its reservation uses it up: the goods leave, one use row stands for the
entry, and the open rest drops; above the rest it is refused, and once used up the reservation is
closed."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import company_ctx
from erpclaw_stock import reservations as rsv
from erpclaw_stock import service as stock
from erpclaw_stock import tables as t

from issue_reservation_books import fresh, ordered, refused, reserve

D = Decimal


def _free(b, item="Widget"):
    with b.engine.connect() as conn:
        return rsv.free_quantity(company_ctx(conn, company_id=b.company), b.ids[item])


def _use_rows(b):
    with b.engine.connect() as conn:
        return conn.execute(select(t.reservation_use.c.reservation_id, t.reservation_use.c.qty).where(
            t.reservation_use.c.company_id == b.company)).all()


def test_a_delivery_with_its_reservation_uses_it_up(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    number = made.data["number"]
    order = ordered(b, [{"item": "Widget", "quantity": "40"}])
    card, out = b.run("deliver_order", order=order,
                      items=[{"item": "Widget", "quantity": "40", "reservation": number}])
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    assert b.head("Widget", "Main Warehouse") == (D("60"), D("720.00"))
    rows = _use_rows(b)
    assert len(rows) == 1  # one use row for the one entry the issue made
    assert rows[0].qty == D("40")
    found = _free(b)["warehouses"][0]
    assert (str(found["on_hand"]), str(found["reserved"]), str(found["free"])) == ("60", "0", "60")
    b.verify()


def test_a_delivery_above_the_open_rest_is_refused_with_the_rest(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    order = ordered(b, [{"item": "Widget", "quantity": "50"}])
    r = refused(b, "deliver_order", {"order": order, "items": [
        {"item": "Widget", "quantity": "50", "reservation": number}]})
    assert r.code == "reservation_short"
    assert r.data == {"reservation": number, "open": "40", "asked": "50"}
    assert "40" in str(r)
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))


def test_a_used_up_reservation_is_closed_to_a_further_delivery(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    first = ordered(b, [{"item": "Widget", "quantity": "40"}])
    _, sent = b.run("deliver_order", order=first,
                    items=[{"item": "Widget", "quantity": "40", "reservation": number}])
    assert sent.status == "committed", sent.text
    second = ordered(b, [{"item": "Widget", "quantity": "1"}])
    r = refused(b, "deliver_order", {"order": second, "items": [
        {"item": "Widget", "quantity": "1", "reservation": number}]})
    assert r.code == "reservation_closed"
    assert r.data == {"reservation": number}
    assert r.message == f"{number} has nothing still open."


def test_the_reservation_rows_join_the_issue_read_set(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        out = stock.preview_issue(ctx, date(2026, 3, 12), [
            {"item": b.ids["Widget"], "warehouse": b.ids["Main Warehouse"], "qty": "10"}])
        rid = conn.execute(select(t.reservation.c.id).where(
            t.reservation.c.company_id == b.company,
            t.reservation.c.number == made.data["number"])).scalar_one()
    assert ("stock_reservation", rid) in out["read_set"]


def test_a_part_delivery_leaves_the_rest_open(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    order = ordered(b, [{"item": "Widget", "quantity": "50"}])
    _, out = b.run("deliver_order", order=order,
                   items=[{"item": "Widget", "quantity": "25", "reservation": number}])
    assert out.status == "committed", out.text
    found = _free(b)["warehouses"][0]
    assert (str(found["on_hand"]), str(found["reserved"]), str(found["free"])) == ("75", "15", "60")
    r = refused(b, "deliver_order", {"order": order, "items": [
        {"item": "Widget", "quantity": "16", "reservation": number}]})
    assert r.code == "reservation_short"
    assert r.data == {"reservation": number, "open": "15", "asked": "16"}
    b.verify()
