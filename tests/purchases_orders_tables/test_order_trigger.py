"""The order trigger keeps the fixed columns, the follow dates and the final states."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from erpclaw_purchases import order_tables as ot

import purchases_orders_helpers as helpers


def _order(engine):
    cid = helpers.company(engine)["id"]
    sid = helpers.supplier(engine)["id"]
    order = helpers.order_row(cid, sid)
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.insert().values(**order))
    return order


@pytest.mark.postgres_only("database triggers")
def test_fixed_columns_never_change(engine):
    from datetime import datetime, timezone

    order = _order(engine)
    oid = order["id"]
    paints = [
        ("number", "PO-2026-00002"),
        ("supplier_id", order["supplier_id"]),
        ("currency", "EUR"),
        ("order_date", date(2026, 11, 11)),
        ("created_at", datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)),
    ]
    # A change to the supplier needs a second supplier to move to.
    second = helpers.supplier(engine, "Second Supplier")["id"]
    paints[1] = ("supplier_id", second)
    for column, value in paints:
        with pytest.raises(DBAPIError, match="purchase_order"):
            with engine.begin() as conn:
                conn.execute(ot.purchase_order.update().where(
                    ot.purchase_order.c.id == oid).values(**{column: value}))


@pytest.mark.postgres_only("database triggers")
def test_follow_date_is_set_once(engine):
    order = _order(engine)
    oid = order["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(sent_at=date(2026, 11, 12)))
    with pytest.raises(DBAPIError, match="sent_at is set once"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.id == oid).values(sent_at=date(2026, 11, 13)))


@pytest.mark.postgres_only("database triggers")
def test_revision_only_grows(engine):
    order = _order(engine)
    oid = order["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(revision=2))
    with pytest.raises(DBAPIError, match="revision only grows"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.id == oid).values(revision=1))


@pytest.mark.postgres_only("database triggers")
def test_cancelled_only_from_early_statuses(engine):
    order = _order(engine)
    oid = order["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="received"))
    with pytest.raises(DBAPIError, match="cancelled only from"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.id == oid).values(status="cancelled"))


@pytest.mark.postgres_only("database triggers")
def test_change_after_cancelled_is_refused(engine):
    order = _order(engine)
    oid = order["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(
            status="cancelled", cancelled_at=date(2026, 11, 13)))
    with pytest.raises(DBAPIError, match="never changes again"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.id == oid).values(total=Decimal("310.00")))


@pytest.mark.postgres_only("database triggers")
def test_change_after_close_date_is_refused(engine):
    order = _order(engine)
    oid = order["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(closed_at=date(2026, 11, 18)))
    with pytest.raises(DBAPIError, match="never changes again"):
        with engine.begin() as conn:
            conn.execute(ot.purchase_order.update().where(
                ot.purchase_order.c.id == oid).values(total=Decimal("310.00")))


def test_back_moves_are_allowed(engine):
    order = _order(engine)
    oid = order["id"]
    with engine.begin() as conn:
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="received"))
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="partly_received"))
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="billed"))
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="partly_received"))
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="closed"))
        conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == oid).values(status="submitted"))
    with engine.connect() as conn:
        status = conn.execute(select(ot.purchase_order.c.status).where(
            ot.purchase_order.c.id == oid)).scalar_one()
    assert status == "submitted"
