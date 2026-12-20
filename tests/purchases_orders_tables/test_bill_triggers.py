"""The bill guards admit the hold words, the cover and the first clearing."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t

import purchases_orders_helpers as helpers


def _submitted_bill(engine):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    aid = helpers.expense_account(engine)["id"]
    bill = helpers.bill_row(cid, sid)
    line = helpers.bill_line_row(cid, bill["id"], aid)
    with engine.begin() as conn:
        conn.execute(t.purchase_bill.insert().values(**bill))
        conn.execute(t.purchase_bill_line.insert().values(**line))
        conn.execute(t.purchase_bill.update().where(
            t.purchase_bill.c.id == bill["id"]).values(status="submitted"))
    return bill, line


@pytest.mark.postgres_only("database triggers")
def test_hold_reason_alone_may_change_on_submitted(engine):
    bill, _ = _submitted_bill(engine)
    with engine.begin() as conn:
        conn.execute(t.purchase_bill.update().where(
            t.purchase_bill.c.id == bill["id"]).values(hold_reason="waiting on approval"))
    with engine.connect() as conn:
        got = conn.execute(select(t.purchase_bill.c.hold_reason).where(
            t.purchase_bill.c.id == bill["id"])).scalar_one()
    assert got == "waiting on approval"
    with pytest.raises(DBAPIError, match="refused once it is submitted"):
        with engine.begin() as conn:
            conn.execute(t.purchase_bill.update().where(
                t.purchase_bill.c.id == bill["id"]).values(
                hold_reason="again", total=Decimal("300.00")))


@pytest.mark.postgres_only("database triggers")
def test_cover_sets_the_link_once(engine):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    iid = helpers.item(engine)["id"]
    aid = helpers.expense_account(engine)["id"]
    order = helpers.order_row(cid, sid)
    oline = helpers.order_line_row(cid, order["id"], iid)
    bill = helpers.bill_row(cid, sid)
    line = helpers.bill_line_row(cid, bill["id"], aid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order_line.insert().values(**oline))
        conn.execute(t.purchase_bill.insert().values(**bill))
        conn.execute(t.purchase_bill_line.insert().values(**line))
        conn.execute(t.purchase_bill.update().where(
            t.purchase_bill.c.id == bill["id"]).values(status="submitted"))
        conn.execute(t.purchase_bill_line.update().where(
            t.purchase_bill_line.c.id == line["id"]).values(
            order_line_id=oline["id"], item_id=iid, quantity="6", rate="30.00"))
    with engine.connect() as conn:
        got = dict(conn.execute(select(t.purchase_bill_line).where(
            t.purchase_bill_line.c.id == line["id"])).mappings().one())
    assert got["order_line_id"] == oline["id"] and got["quantity"] == Decimal("6")
    with pytest.raises(DBAPIError, match="UPDATE refused"):
        with engine.begin() as conn:
            conn.execute(t.purchase_bill_line.update().where(
                t.purchase_bill_line.c.id == line["id"]).values(quantity="7"))


@pytest.mark.postgres_only("database triggers")
def test_first_clearing_is_allowed_once(engine):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    iid = helpers.item(engine)["id"]
    aid = helpers.expense_account(engine)["id"]
    order = helpers.order_row(cid, sid)
    oline = helpers.order_line_row(cid, order["id"], iid)
    bill = helpers.bill_row(cid, sid)
    line = helpers.bill_line_row(
        cid, bill["id"], aid, item_id=iid, order_line_id=None, quantity="6", rate="30.00")
    # The goods link is set at insert, with no clearing yet.
    line["order_line_id"] = None
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order_line.insert().values(**oline))
        conn.execute(t.purchase_bill.insert().values(**bill))
        line["order_line_id"] = oline["id"]
        conn.execute(t.purchase_bill_line.insert().values(**line))
        conn.execute(t.purchase_bill_line.update().where(
            t.purchase_bill_line.c.id == line["id"]).values(cleared=Decimal("180.00")))
    with engine.connect() as conn:
        got = conn.execute(select(t.purchase_bill_line.c.cleared).where(
            t.purchase_bill_line.c.id == line["id"])).scalar_one()
    assert got == Decimal("180.00")
    with pytest.raises(DBAPIError, match="UPDATE refused"):
        with engine.begin() as conn:
            conn.execute(t.purchase_bill_line.update().where(
                t.purchase_bill_line.c.id == line["id"]).values(cleared=Decimal("170.00")))
