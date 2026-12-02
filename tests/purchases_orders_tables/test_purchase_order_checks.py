"""The new checks refuse bad rows."""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t

import purchases_orders_helpers as helpers


def _ids(engine):
    cid = helpers.company(engine)["id"]
    sup = helpers.supplier(engine)
    itm = helpers.item(engine)
    acc = helpers.expense_account(engine)
    return cid, sup["id"], itm["id"], acc["id"]


def _order_with_line(engine, cid, sid, iid):
    order = helpers.order_row(cid, sid)
    line = helpers.order_line_row(cid, order["id"], iid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order_line.insert().values(**line))
    return order, line


def _receipt_with_line(engine, cid, sid, order, line):
    receipt = helpers.receipt_row(cid, order["id"], sid)
    rline = helpers.receipt_line_row(cid, receipt["id"], line["id"])
    with engine.begin() as conn:
        conn.execute(ot.purchase_receipt.insert().values(**receipt))
        conn.execute(ot.purchase_receipt_line.insert().values(**rline))
    return receipt, rline


def test_negative_rejected_is_refused(engine):
    cid, sid, iid, _ = _ids(engine)
    order, line = _order_with_line(engine, cid, sid, iid)
    receipt = helpers.receipt_row(cid, order["id"], sid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_receipt.insert().values(**receipt))
    bad = helpers.receipt_line_row(cid, receipt["id"], line["id"], rejected="-1", accepted="7")
    with pytest.raises(DBAPIError, match="ck_purchase_receipt_line_rejected"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_receipt_line.insert().values(**bad))


def test_accepted_must_be_received_less_rejected(engine):
    cid, sid, iid, _ = _ids(engine)
    order, line = _order_with_line(engine, cid, sid, iid)
    receipt = helpers.receipt_row(cid, order["id"], sid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_receipt.insert().values(**receipt))
    bad = helpers.receipt_line_row(cid, receipt["id"], line["id"], received="6", rejected="0", accepted="5")
    with pytest.raises(DBAPIError, match="ck_purchase_receipt_line_accepted_math"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_receipt_line.insert().values(**bad))


def test_discount_of_100_is_refused(engine):
    cid, sid, iid, _ = _ids(engine)
    order = helpers.order_row(cid, sid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
    bad = helpers.order_line_row(cid, order["id"], iid, discount_percent="100")
    with pytest.raises(DBAPIError, match="ck_purchase_order_line_discount_percent_range"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_order_line.insert().values(**bad))


def test_percent_with_three_places_is_refused(engine):
    cid, _, _, _ = _ids(engine)
    bad = helpers.settings_row(cid, quantity_percent="10.123")
    with pytest.raises(DBAPIError, match="ck_purchase_match_settings_quantity_percent_shape"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_match_settings.insert().values(**bad))


def test_item_with_no_quantity_is_refused(engine):
    cid, sid, iid, aid = _ids(engine)
    bill = helpers.bill_row(cid, sid)
    with engine.begin() as conn:
        conn.execute(t.purchase_bill.insert().values(**bill))
    bad = helpers.bill_line_row(cid, bill["id"], aid, item_id=iid, quantity=None, rate="30.00")
    with pytest.raises(DBAPIError, match="ck_purchase_bill_line_item_group"):
        with engine.begin() as conn:
            conn.execute(t.purchase_bill_line.insert().values(**bad))


def test_receipt_link_with_no_order_link_is_refused(engine):
    cid, sid, iid, aid = _ids(engine)
    order, line = _order_with_line(engine, cid, sid, iid)
    _, rline = _receipt_with_line(engine, cid, sid, order, line)
    bill = helpers.bill_row(cid, sid)
    with engine.begin() as conn:
        conn.execute(t.purchase_bill.insert().values(**bill))
    bad = helpers.bill_line_row(
        cid, bill["id"], aid, item_id=iid, quantity="6", rate="30.00",
        order_line_id=None, receipt_line_id=rline["id"])
    with pytest.raises(DBAPIError, match="ck_purchase_bill_line_receipt_needs_order"):
        with engine.begin() as conn:
            conn.execute(t.purchase_bill_line.insert().values(**bad))
