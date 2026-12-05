"""What could not be picked: the owner names the item and how many were not picked; the confirm records the rest as
picked, the last line of the plan first, and the delivery that carries the pick delivers only what was picked. A
short that names nothing on the list, more than it holds, or all of it is refused."""
from __future__ import annotations

from decimal import Decimal

from pick_delivery_books import (bin_stock, binned, confirm, deliver, figures, fresh, lines, order, pick, pick_row,
                                 refused)


def test_a_short_line_is_picked_less_and_delivered_as_picked(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "50"))
    pick(b, number)

    shown, out = confirm(b, "PK-2026-00001", short=[{"item": "Widget", "quantity": "10"}])
    assert figures(shown) == {"Widget": ["40"], "Not picked Widget": ["10"]}
    assert lines(shown, "Widget", "Not picked Widget") == [
        ["Widget", "40 unit picked: 40 from bin A-01"],
        ["Not picked Widget", "10 unit of Widget could not be picked"]]
    assert pick_row(b, "PK-2026-00001")["picked"] == ["40"]

    shown, out = deliver(b, number, pick="PK-2026-00001")
    assert figures(shown)["Cost"] == ["480.00"]
    assert lines(shown, "Deliver", "Picked") == [["Deliver", "40 x Widget (of 50 ordered)"],
                                                 ["Picked", "40 from bin A-01"]]
    assert out.data["status"] == "partly_delivered"
    assert b.head("Widget", "Main Warehouse") == (Decimal(60), Decimal("720.00"))
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "60")]


def test_a_short_in_a_named_bin_takes_from_that_bin(engine):
    b = binned(engine)
    approved_bins(b)
    number = order(b, "Hooli", ("Widget", "70"))
    shown, _ = pick(b, number)
    assert figures(shown)["50 x Widget from A-01"] == ["50"]
    shown, _ = confirm(b, "PK-2026-00001", short=[{"item": "Widget", "quantity": "5", "bin": "A-01"}])
    assert lines(shown, "Widget") == [["Widget", "65 unit picked: 45 from bin A-01; 20 from bin B-01"]]
    assert pick_row(b, "PK-2026-00001")["picked"] == ["45", "20"]
    deliver(b, number, pick="PK-2026-00001")
    assert bin_stock(b) == [("bin_qty", "Main Warehouse | A-01 | Widget", "5"),
                            ("bin_qty", "Main Warehouse | B-01 | Widget", "30")]


def approved_bins(b) -> None:
    """Bin B-01 beside A-01, with 50 widgets moved into it: A-01 50, B-01 50."""
    from pick_delivery_books import approved

    approved(b, "add_bin", warehouse="Main Warehouse", code="B-01")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Widget", quantity="50", from_bin="A-01",
             to_bin="B-01")


def test_a_short_that_does_not_fit_the_list_is_refused(engine):
    b = fresh(engine)
    b.item("Gizmo", "60.00")
    number = order(b, "Acme Corporation", ("Widget", "20"))
    pick(b, number)
    over = refused(b, "confirm_pick", {"pick": "PK-2026-00001", "short": [{"item": "Widget", "quantity": "25"}]})
    assert over.code == "short_over_pick" and "20" in over.args[0]
    other = refused(b, "confirm_pick", {"pick": "PK-2026-00001", "short": [{"item": "Gizmo", "quantity": "1"}]})
    assert other.code == "short_not_on_pick" and "Gizmo" in other.args[0]
    lot = refused(b, "confirm_pick", {"pick": "PK-2026-00001",
                                      "short": [{"item": "Widget", "quantity": "1", "lot": "L-9"}]})
    assert lot.code == "short_not_on_pick"
    everything = refused(b, "confirm_pick", {"pick": "PK-2026-00001",
                                             "short": [{"item": "Widget", "quantity": "20"}]})
    assert everything.code == "nothing_picked"
    assert pick_row(b, "PK-2026-00001")["status"] == "open"
