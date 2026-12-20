"""The runtime login writes the new tables exactly as the policy allows."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import DBAPIError

from erpclaw_core.db import make_engine
from erpclaw_purchases import order_tables as ot

import purchases_orders_helpers as helpers


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    try:
        yield eng
    finally:
        eng.dispose()


def _base(engine):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    iid = helpers.item(engine)["id"]
    return cid, sid, iid


@pytest.mark.postgres_only("roles and grants")
def test_order_insert_and_named_update(engine, rt):
    cid, sid, _ = _base(engine)
    order = helpers.order_row(cid, sid)
    with rt.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(total=Decimal("310.00")))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.id == order["id"]).values(number="PO-2026-00002"))


@pytest.mark.postgres_only("roles and grants")
def test_order_line_update_and_clean_delete(engine, rt):
    cid, sid, iid = _base(engine)
    order = helpers.order_row(cid, sid)
    line = helpers.order_line_row(cid, order["id"], iid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order_line.insert().values(**line))
    with rt.begin() as conn:
        conn.execute(ot.purchase_order_line.update().where(
            ot.purchase_order_line.c.id == line["id"]).values(quantity="11"))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(ot.purchase_order_line.update().where(
                ot.purchase_order_line.c.id == line["id"]).values(item_id=iid))
    with rt.begin() as conn:
        conn.execute(ot.purchase_order_line.delete().where(
            ot.purchase_order_line.c.id == line["id"]))


@pytest.mark.postgres_only("roles and grants")
def test_receipt_cancel_update(engine, rt):
    cid, sid, iid = _base(engine)
    order = helpers.order_row(cid, sid)
    line = helpers.order_line_row(cid, order["id"], iid)
    receipt = helpers.receipt_row(cid, order["id"], sid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order_line.insert().values(**line))
        conn.execute(ot.purchase_receipt.insert().values(**receipt))
    from erpclaw_core.common import new_id
    with rt.begin() as conn:
        conn.execute(ot.purchase_receipt.update().where(
            ot.purchase_receipt.c.id == receipt["id"]).values(
            status="cancelled", cancel_operation_key=new_id()))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(ot.purchase_receipt.update().where(
                ot.purchase_receipt.c.id == receipt["id"]).values(total=Decimal("10.00")))


def test_match_settings_update(engine, rt):
    cid, _, _ = _base(engine)
    settings = helpers.settings_row(cid)
    with rt.begin() as conn:
        conn.execute(ot.purchase_match_settings.insert().values(**settings))
        conn.execute(ot.purchase_match_settings.update().where(
            ot.purchase_match_settings.c.company_id == cid).values(quantity_percent="5"))


@pytest.mark.postgres_only("roles and grants")
def test_insert_only_table_refuses_runtime_update_and_delete(engine, rt):
    cid, sid, iid = _base(engine)
    order = helpers.order_row(cid, sid)
    line = helpers.order_line_row(cid, order["id"], iid)
    receipt = helpers.receipt_row(cid, order["id"], sid)
    rline = helpers.receipt_line_row(cid, receipt["id"], line["id"])
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
        conn.execute(ot.purchase_order_line.insert().values(**line))
        conn.execute(ot.purchase_receipt.insert().values(**receipt))
        conn.execute(ot.purchase_receipt_line.insert().values(**rline))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(ot.purchase_receipt_line.update().where(
                ot.purchase_receipt_line.c.id == rline["id"]).values(reason="x"))
    with pytest.raises(DBAPIError, match="permission denied"):
        with rt.begin() as conn:
            conn.execute(ot.purchase_receipt_line.delete().where(
                ot.purchase_receipt_line.c.id == rline["id"]))
