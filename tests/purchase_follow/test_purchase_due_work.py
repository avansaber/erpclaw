"""The purchase due-work read: late lines, orders unconfirmed past 14 days, and
received goods not billed yet.

The read writes nothing and makes no card; the daily run counts on that.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import follow
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases.tables import purchase_bill

from follow_setup import (HOUSING, SUPPLIER, WIRE, add_supplier, context, mark_sent, plant_receipt, refresh,
                          stock_order)


def _run(ctx, on: date | None = None) -> dict:
    out = follow.due_work_fn(ctx, follow.DueWorkIn.model_validate({"date": on}))
    return follow.DueWorkOut.model_validate(out).model_dump(mode="json")


def test_quiet_books_have_no_purchase_work_due(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        stock_order(ctx)
        assert _run(ctx) == {"count": 0, "summary": "No purchase work is due."}


def test_each_kind_due_adds_its_words(engine):
    """A late line, an order unconfirmed past 14 days, and a receipt with no
    bill: three counts, one line of words each."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        late = stock_order(ctx, delivery="2026-11-10",
                           lines=[{"item": HOUSING, "quantity": "6", "rate": "66.00"}])
        plant_receipt(ctx, late, "PRN-2026-00001", "2", rate="66.00")
        assert refresh(ctx, late) == "partly_received"
        waiting = stock_order(ctx, delivery="2026-11-25",
                              lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        assert mark_sent(ctx, waiting, date(2026, 10, 20)) == "sent"
        assert _run(ctx, date(2026, 11, 15)) == {
            "count": 3,
            "summary": ("1 purchase order line is late. "
                        "1 purchase order waits for confirmation past 14 days. "
                        "Received goods wait to be billed.")}
        assert _run(ctx, date(2026, 11, 5)) == {
            "count": 2,
            "summary": ("1 purchase order waits for confirmation past 14 days. "
                        "Received goods wait to be billed.")}


def test_due_work_read_writes_nothing(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx, delivery="2026-11-10")
        mark_sent(ctx, order, date(2026, 10, 20))
        plant_receipt(ctx, order, "PRN-2026-00001", "4")
        refresh(ctx, order)

        def picture():
            orders = ctx.conn.execute(select(
                ot.purchase_order.c.number, ot.purchase_order.c.status,
                ot.purchase_order.c.sent_at, ot.purchase_order.c.confirmed_at,
                ot.purchase_order.c.confirmation_no).order_by(
                ot.purchase_order.c.number)).all()
            counts = [ctx.conn.execute(select(func.count()).select_from(t)).scalar_one()
                      for t in (ot.purchase_order, ot.purchase_order_line, ot.purchase_receipt,
                                ot.purchase_receipt_line, purchase_bill)]
            return ([tuple(r) for r in orders], counts)

        before = picture()
        out = follow.DueWorkOut.model_validate(follow.due_work_fn(
            ctx, follow.DueWorkIn.model_validate({"date": date(2026, 11, 15)})))
        assert out.count == 3
        assert picture() == before


def test_due_work_service_is_registered_and_declared():
    load_plugins()
    service = REGISTRY.services["purchases.due_work"]
    assert service.effect == "read"
    assert service.input_model is follow.DueWorkIn
    assert service.output_model is follow.DueWorkOut
    manifest = REGISTRY.plugins["purchases"].manifest
    assert [d.service for d in manifest.due_work] == ["due_work", "reorder_due_work"]
    assert manifest.due_work[0].batches == []
    assert "due_work" in [s.name for s in manifest.services]
    assert follow.DUE_WORK in REGISTRY.plugins["purchases"].services
