"""The daily reorder line: its count and words, that it writes nothing, and its declaration."""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import reorder, reorder_tables as rt

from reorder_books import due_line, fresh, set_level


def test_quiet_books_have_no_reorder_line(engine):
    b = fresh(engine)
    assert due_line(b) == {"count": 0, "summary": "No items sit at or under their reorder level."}
    set_level(b, item="Widget", level="20", quantity="50")
    assert due_line(b) == {"count": 0, "summary": "No items sit at or under their reorder level."}


def test_the_line_counts_and_names(engine):
    b = fresh(engine)
    set_level(b, item="Gizmo", level="99", quantity="20")
    set_level(b, item="Widget", level="20", quantity="50")
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Widget", "quantity": "85", "rate": "20.00"}])
    assert due_line(b) == {"count": 1, "summary": "1 item sits at or under its reorder level."}
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Gizmo", "quantity": "70", "rate": "60.00"}])
    assert due_line(b, date(2026, 11, 15)) == {
        "count": 2, "summary": "2 items sit at or under their reorder level."}


def test_the_line_writes_nothing(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="20", quantity="50")
    b.run("create_invoice", customer="Acme Corporation",
          items=[{"item": "Widget", "quantity": "85", "rate": "20.00"}])

    def picture():
        with b.engine.connect() as conn:
            rows = conn.execute(select(
                rt.purchase_reorder_level.c.item_id, rt.purchase_reorder_level.c.warehouse_id,
                rt.purchase_reorder_level.c.level, rt.purchase_reorder_level.c.reorder_qty).where(
                rt.purchase_reorder_level.c.company_id == b.company).order_by(
                rt.purchase_reorder_level.c.item_id)).all()
            counts = [conn.execute(select(func.count()).select_from(t).where(
                t.c.company_id == b.company)).scalar_one() for t in (
                    rt.purchase_reorder_level, ot.purchase_order, ot.purchase_order_line)]
        return ([tuple(r) for r in rows], counts)

    before = picture()
    assert due_line(b, date(2026, 11, 15))["count"] == 1
    assert picture() == before


def test_the_line_is_registered_and_declared():
    load_plugins()
    service = REGISTRY.services["purchases.reorder_due_work"]
    assert service.effect == "read"
    assert service.input_model is reorder.ReorderDueWorkIn
    assert service.output_model is reorder.ReorderDueWorkOut
    manifest = REGISTRY.plugins["purchases"].manifest
    kinds = {d.service: d for d in manifest.due_work}
    assert kinds["reorder_due_work"].batches == []
    assert "reorder_due_work" in [s.name for s in manifest.services]
    assert reorder.REORDER_DUE_WORK in REGISTRY.plugins["purchases"].services
