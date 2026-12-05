"""Free stock read again at the confirm: when the goods a pick list holds left since it was made (another delivery
took them, or they moved out of the picked bin), the confirm is refused as short now, naming the free figure, and
nothing is recorded; naming what could not be picked lets it through."""
from __future__ import annotations

from pick_delivery_books import approved, binned, confirm, deliver, figures, fresh, order, pick, pick_row, refused


def test_stock_delivered_since_the_list_was_made_is_short_now(engine):
    b = fresh(engine)
    acme = order(b, "Acme Corporation", ("Widget", "50"))
    pick(b, acme)
    deliver(b, order(b, "Hooli", ("Widget", "60")))  # a delivery without a pick takes on-hand stock

    short = refused(b, "confirm_pick", {"pick": "PK-2026-00001"})
    assert short.code == "pick_short_now"
    assert "Only 40 unit of Widget are free in Main Warehouse now" in short.args[0]
    assert "PK-2026-00001 holds 50" in short.args[0]
    row = pick_row(b, "PK-2026-00001")
    assert (row["status"], row["picked"]) == ("open", ["0"])

    shown, _ = confirm(b, "PK-2026-00001", short=[{"item": "Widget", "quantity": "10"}])
    assert figures(shown)["Widget"] == ["40"]
    assert pick_row(b, "PK-2026-00001")["status"] == "picked"


def test_goods_moved_out_of_the_picked_bin_are_short_now(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "50"))
    pick(b, number)
    approved(b, "add_bin", warehouse="Main Warehouse", code="B-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="60", from_bin="A-01",
             to_bin="B-01")

    short = refused(b, "confirm_pick", {"pick": "PK-2026-00001"})
    assert short.code == "pick_short_now"
    assert "free in bin A-01 in Main Warehouse now" in short.args[0]
    assert pick_row(b, "PK-2026-00001")["status"] == "open"
