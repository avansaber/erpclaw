"""The warehouse plugin is optional: while it is off, a delivery with a pick is refused as not available and nothing
is written, and a delivery without a pick works as it always has."""
from __future__ import annotations

from decimal import Decimal

from pick_delivery_books import confirm, deliver, deliveries, figures, fresh, lines, order, pick, refused

from erpclaw_core.plugins import disable_plugin


def test_a_pick_needs_the_warehouse_plugin(engine):
    b = fresh(engine)
    number = order(b, "Acme Corporation", ("Widget", "20"))
    pick(b, number)
    confirm(b, "PK-2026-00001")
    with engine.begin() as conn:
        disable_plugin(conn, "warehouse")

    off = refused(b, "deliver_order", {"order": number, "pick": "PK-2026-00001"})
    assert off.code == "pick_not_available" and "warehouse plugin" in off.args[0]
    assert deliveries(b) == 0
    assert b.head("Widget", "Main Warehouse") == (Decimal(100), Decimal("1200.00"))

    shown, out = deliver(b, number)
    assert figures(shown)["Cost"] == ["240.00"]
    assert lines(shown, "Pick list", "Picked") == []
    assert out.data["status"] == "delivered"
