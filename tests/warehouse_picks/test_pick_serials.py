"""An item tracked by serial: each pick line names one serial, by number, and a serial on another open list is not
picked again.
"""
from __future__ import annotations

from pick_books import amounts, figures, fresh, order, pick, read, receive_goods, refused, tracked_item


def test_each_serial_is_named_once(engine):
    b = fresh(engine)
    tracked_item(b, "Pump", serial_tracked=True)
    receive_goods(b, "Pump", "3", "100.00", first_serial="P-101", serial_count=3)

    shown, out = pick(b, order(b, "Acme Corporation", ("Pump", "2")))
    assert figures(shown) == {"1 x Pump, serial P-101": ["1"], "1 x Pump, serial P-102": ["1"],
                              "Free after Pump": ["1"]}
    assert amounts(read(b, "get_pick_list", pick=out.data["number"])) == [
        ("to_pick", "Pump | unassigned | serial P-101", "1"), ("picked", "Pump | unassigned | serial P-101", "0"),
        ("to_pick", "Pump | unassigned | serial P-102", "1"), ("picked", "Pump | unassigned | serial P-102", "0")]

    shown, _ = pick(b, order(b, "Hooli", ("Pump", "1")))
    assert figures(shown) == {"1 x Pump, serial P-103": ["1"], "Free after Pump": ["0"]}
    short = refused(b, "make_pick_list", {"order": order(b, "Initech", ("Pump", "1"))})
    assert short.code == "pick_short" and "Pump" in short.args[0]
