"""Scans that name what is on the pick list pass: an item's barcode, the bin a line picks from, the lot a line picks,
and a package of the list. The card shows what each scan named; a bin or lot that is not on the list is a mismatch,
named. A pack's own barcode that stock knows for an item is refused."""
from __future__ import annotations

from scan_label_books import (approved, bin_code, binned, coded, confirm, fresh, lines, order, pack, packages, pick,
                              pick_row, picked, receive_goods, refused, tracked_item)


def test_an_item_and_its_bin_scanned_at_confirm(engine):
    b = binned(engine)
    coded(b, "W-1", "Widget", type="plain")
    bin_code(b, "BIN-A01")
    approved(b, "add_bin", warehouse="Main Warehouse", code="B-02")
    bin_code(b, "BIN-B02", "B-02")
    number = pick(b, order(b, "Acme Corporation", ("Widget", "10")))[1].data["number"]
    out = refused(b, "confirm_pick", {"pick": number, "scans": ["BIN-B02"]})
    assert out.code == "scan_mismatch" and "bin B-02 in Main Warehouse" in out.args[0]
    shown, done = confirm(b, number, scans=[" W-1 ", "BIN-A01"])
    assert lines(shown, "Scans") == [["Scans", "W-1: Widget; BIN-A01: bin A-01"]]
    assert done.data == {"number": number}
    assert pick_row(b, number)["status"] == "picked"


def test_a_lot_on_the_pick_is_scanned_and_another_lot_is_a_mismatch(engine):
    b = fresh(engine)
    tracked_item(b, "Bolt", lot_tracked=True)
    receive_goods(b, "Bolt", "10", "2.00", lot="L-1", expiry="2027-01-01")
    receive_goods(b, "Bolt", "10", "2.00", lot="L-2", expiry="2027-06-01")
    number = pick(b, order(b, "Acme Corporation", ("Bolt", "5")))[1].data["number"]
    out = refused(b, "confirm_pick", {"pick": number, "scans": ["L-2"]})
    assert out.code == "scan_mismatch"
    assert out.args[0] == "Scan L-2 is lot L-2, which is not on pick list PK-2026-00001; nothing was saved."
    shown, _ = confirm(b, number, scans=["L-1"])
    assert lines(shown, "Scans") == [["Scans", "L-1: lot of Bolt"]]


def test_a_package_of_the_pick_is_scanned_at_pack(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "10"))
    pack(b, number, ("Widget", "4"), barcode="BOX-1")
    shown, _ = pack(b, number, ("Widget", "6"), scans=["BOX-1"])
    assert lines(shown, "Scans") == [["Scans", "BOX-1: package PKG-2026-00001"]]
    assert [p["number"] for p in packages(b)] == ["PKG-2026-00001", "PKG-2026-00002"]


def test_a_package_barcode_stock_knows_is_refused(engine):
    b = binned(engine)
    coded(b, "W-1", "Widget", type="plain")
    bin_code(b, "BIN-A01")
    number = picked(b, "Acme Corporation", ("Widget", "10"))
    fields = {"pick": number, "lines": [{"item": "Widget", "quantity": "10"}]}
    item = refused(b, "pack_pick", {**fields, "barcode": "W-1"})
    assert item.code == "barcode_exists" and item.args[0] == "W-1 is already the barcode of Widget."
    place = refused(b, "pack_pick", {**fields, "barcode": "BIN-A01"})
    assert place.code == "barcode_exists" and place.args[0] == "BIN-A01 is already the barcode of bin A-01."
    assert packages(b) == []
