"""What a scan refuses at confirm and at pack: a barcode of an item that is not on the pick list (the worked example:
the picker scans Gizmo's G-9 on a Widget pick), a code that names nothing in the books, a code in another case, and
a package of another pick list. Nothing is saved: the pick stays open with nothing picked, and no package is made."""
from __future__ import annotations

from scan_label_books import (amounts, coded, confirm, fresh, order, pack, packages, pick, pick_row, picked, read,
                              refused, with_gizmo)


def _widget_pick(engine) -> tuple:
    b = with_gizmo(fresh(engine))
    coded(b, "W-1", "Widget", type="plain")
    coded(b, "G-9", "Gizmo", type="plain")
    number = order(b, "Acme Corporation", ("Widget", "10"))
    return b, pick(b, number)[1].data["number"]


def test_a_scan_of_another_item_refuses_the_confirm_and_saves_nothing(engine):
    b, number = _widget_pick(engine)
    assert number == "PK-2026-00001"
    out = refused(b, "confirm_pick", {"pick": number, "scans": ["G-9"]})
    assert out.code == "scan_mismatch"
    assert out.args[0] == "Scan G-9 is Gizmo, which is not on pick list PK-2026-00001; nothing was saved."
    assert out.data["scan"] == "G-9" and out.data["field"] == "scans"
    row = pick_row(b, number)
    assert row["status"] == "open" and row["picked"] == ["0"]
    shown = read(b, "get_pick_list", pick=number)
    assert shown.data["status"] == "open"
    assert amounts(shown) == [("to_pick", "Widget | unassigned", "10"), ("picked", "Widget | unassigned", "0")]
    # one good scan before the wrong one changes nothing either
    assert refused(b, "confirm_pick", {"pick": number, "scans": ["W-1", "G-9"]}).code == "scan_mismatch"
    assert pick_row(b, number)["status"] == "open"


def test_a_scan_that_names_nothing_is_unknown_and_never_guessed(engine):
    b, number = _widget_pick(engine)
    unknown = refused(b, "confirm_pick", {"pick": number, "scans": ["NOPE-1"]})
    assert unknown.code == "scan_unknown"
    assert unknown.args[0] == "No barcode, lot or serial number NOPE-1 is in these books; nothing was saved."
    # exact text only: another case, a part of the code, or the item's name is no match
    for said in ("w-1", "W-", "W-11", "Widget"):
        assert refused(b, "confirm_pick", {"pick": number, "scans": [said]}).code == "scan_unknown", said
    assert pick_row(b, number)["status"] == "open"


def test_a_scan_at_pack_refuses_as_at_confirm(engine):
    b, number = _widget_pick(engine)
    confirm(b, number)
    fields = {"pick": number, "lines": [{"item": "Widget", "quantity": "10"}]}
    assert refused(b, "pack_pick", {**fields, "scans": ["G-9"]}).code == "scan_mismatch"
    assert refused(b, "pack_pick", {**fields, "scans": ["NOPE-1"]}).code == "scan_unknown"
    assert packages(b) == []


def test_a_package_of_another_pick_is_a_mismatch(engine):
    b = fresh(engine)
    first = picked(b, "Acme Corporation", ("Widget", "10"))
    pack(b, first, ("Widget", "10"), barcode="BOX-1")
    second = order(b, "Hooli", ("Widget", "5"))
    other = pick(b, second)[1].data["number"]
    out = refused(b, "confirm_pick", {"pick": other, "scans": ["BOX-1"]})
    assert out.code == "scan_mismatch"
    assert out.args[0] == ("Scan BOX-1 is package PKG-2026-00001, which is not on pick list PK-2026-00002; nothing "
                           "was saved.")
    assert pick_row(b, other)["status"] == "open"
