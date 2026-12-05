"""Packages of one pick: two boxes share a pick's picked goods, each with its own number, and the slip lists both;
a closed package and an open one; lots packed by number; and packing is no gate: the delivery that carries the pick
goes out packed or not, posts once, and leaves the packages on the slip."""
from __future__ import annotations

from decimal import Decimal

from packing_books import (approved, deliver, figures, fresh, ledger_lines, lines, pack, packages, pick_row, picked,
                           receive_goods, slip, stock_figures, tracked_item)


def test_two_packages_of_one_pick(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"))
    before, stock = ledger_lines(b), stock_figures(b)

    shown, out = pack(b, number, ("Widget", "20"), kind="pallet", barcode="PAL-7", close=True)
    assert figures(shown) == {"Widget": ["20"]}
    assert lines(shown, "Package", "Widget") == [
        ["Package", "a new pallet with barcode PAL-7, closed: the goods are in it"],
        ["Widget", "20 unit into this pallet; 10 picked still to pack"]]
    assert out.data == {"number": "PKG-2026-00001"}
    shown, out = pack(b, number, ("Widget", "10"), kind="envelope")
    assert lines(shown, "Package", "Widget") == [
        ["Package", "a new envelope, left open"],
        ["Widget", "10 unit into this envelope; nothing picked is left to pack"]]
    assert out.data == {"number": "PKG-2026-00002"}
    assert ledger_lines(b) == before and stock_figures(b) == stock

    got = slip(b, number)
    assert got.data == {"pick": "PK-2026-00001", "count": 2}
    assert [(a.what, a.of, a.value) for a in got.amounts] == [("packed", "PKG-2026-00001 | Widget", "20"),
                                                              ("packed", "PKG-2026-00002 | Widget", "10")]
    assert got.text.splitlines()[1:] == ["PKG-2026-00001 (pallet, barcode PAL-7, closed): 20 unit of Widget",
                                         "PKG-2026-00002 (envelope, open): 10 unit of Widget"]
    assert [(p["kind"], p["status"], [q for _, _, q in p["lines"]]) for p in packages(b)] == [
        ("pallet", "closed", ["20"]), ("envelope", "open", ["10"])]


def test_a_closed_package_and_the_next_one_of_the_pick(engine):
    b = fresh(engine)
    number = picked(b, "Hooli", ("Widget", "12"))
    pack(b, number, ("Widget", "5"), close=True)
    # a closed package takes nothing more: the next pack makes the next package of the pick
    _, out = pack(b, number, ("Widget", "7"), close=True)
    assert out.data == {"number": "PKG-2026-00002"}
    assert [(p["number"], p["status"], [q for _, _, q in p["lines"]]) for p in packages(b)] == [
        ("PKG-2026-00001", "closed", ["5"]), ("PKG-2026-00002", "closed", ["7"])]
    assert [(a.of, a.value) for a in slip(b, number).amounts] == [("PKG-2026-00001 | Widget", "5"),
                                                                  ("PKG-2026-00002 | Widget", "7")]


def test_lots_are_packed_by_their_number(engine):
    b = fresh(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "10", "5.00", lot="E-1", expiry="2027-01-31")
    receive_goods(b, "Glass Jar", "10", "5.00", lot="E-2", expiry="2027-06-30")
    number = picked(b, "Initech", ("Glass Jar", "15"))  # all of E-1 and 5 of E-2

    shown, _ = pack(b, number, ("Glass Jar", "4"))  # code takes the picked lines in pick order
    assert lines(shown, "Glass Jar") == [["Glass Jar", "4 each into this box, lot E-1; 11 picked still to pack"]]
    shown, _ = approved(b, "pack_pick", pick=number, lines=[{"item": "Glass Jar", "quantity": "5", "lot": "e-2"}])
    assert lines(shown, "Glass Jar") == [["Glass Jar", "5 each into this box, lot E-2; 6 picked still to pack"]]
    got = slip(b, number)
    assert [(a.of, a.value) for a in got.amounts] == [("PKG-2026-00001 | Glass Jar | lot E-1", "4"),
                                                      ("PKG-2026-00002 | Glass Jar | lot E-2", "5")]
    assert "PKG-2026-00002 (box, open): 5 each of Glass Jar, lot E-2" in got.text.splitlines()


def test_packing_is_no_gate_for_the_delivery(engine):
    b = fresh(engine)
    packed_pick = picked(b, "Acme Corporation", ("Widget", "30"))
    pack(b, packed_pick, ("Widget", "20"), close=True)  # ten picked widgets stay unpacked
    before = ledger_lines(b)
    _, out = deliver(b, "SO-2026-00001", pick=packed_pick)
    assert out.data["status"] == "delivered"
    assert ledger_lines(b) == before + 2  # cost of goods sold against inventory, once
    assert b.head("Widget", "Main Warehouse") == (Decimal(70), Decimal("840.00"))
    assert pick_row(b, packed_pick)["status"] == "done"
    got = slip(b, packed_pick)  # the delivered delivery with its packages is the dispatch record
    assert got.data == {"pick": packed_pick, "count": 1}
    assert got.text.splitlines()[0].endswith(", done.")

    unpacked = picked(b, "Hooli", ("Widget", "10"))
    _, out = deliver(b, "SO-2026-00002", pick=unpacked)
    assert out.data["status"] == "delivered" and pick_row(b, unpacked)["status"] == "done"
    assert slip(b, unpacked).data == {"pick": unpacked, "count": 0}
