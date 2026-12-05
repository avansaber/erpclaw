"""A pick of an item tracked by lot, and one tracked by serial: the delivery that carries the pick issues the picked
lots and serials, and no other, at their cost."""
from __future__ import annotations

from pick_delivery_books import (confirm, deliver, delivery_id, figures, fresh, issued, lines, order, pick,
                                 receive_goods, tracked_item)


def test_the_picked_lots_are_the_lots_delivered(engine):
    b = fresh(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-2", expiry="2027-06-30")
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-1", expiry="2027-01-31")
    number = order(b, "Initech", ("Glass Jar", "50"))
    pick(b, number)  # the sooner expiry first: 40 of E-1, then 10 of E-2

    shown, _ = confirm(b, "PK-2026-00001")
    assert lines(shown, "Glass Jar") == [["Glass Jar", "50 each picked: 40 from no bin, lot E-1; 10 from no bin, "
                                                       "lot E-2"]]
    shown, out = deliver(b, number, pick="PK-2026-00001")
    assert figures(shown)["Cost"] == ["200.00", "50.00"]
    assert lines(shown, "Picked") == [["Picked", "40 from no bin, lot E-1"], ["Picked", "10 from no bin, lot E-2"]]
    assert out.data["status"] == "delivered"
    assert issued(b, delivery_id(b, "DN-2026-00001")) == [("40", "E-1", None), ("10", "E-2", None)]


def test_the_picked_serials_are_the_serials_delivered(engine):
    b = fresh(engine)
    tracked_item(b, "Pump", serial_tracked=True)
    receive_goods(b, "Pump", "3", "100.00", first_serial="P-101", serial_count=3)
    number = order(b, "Acme Corporation", ("Pump", "2"))
    pick(b, number)

    shown, _ = confirm(b, "PK-2026-00001", short=[{"item": "Pump", "quantity": "1", "serial": "P-101"}])
    assert figures(shown) == {"Pump": ["1"], "Not picked Pump": ["1"]}
    assert lines(shown, "Pump") == [["Pump", "1 each picked: 1 from no bin, serial P-102"]]
    shown, out = deliver(b, number, pick="PK-2026-00001", items=[{"item": "Pump", "quantity": "1"}])
    assert lines(shown, "Picked") == [["Picked", "1 from no bin, serial P-102"]]
    assert out.data["status"] == "partly_delivered"
    assert issued(b, delivery_id(b, "DN-2026-00001")) == [("1", None, "P-102")]
