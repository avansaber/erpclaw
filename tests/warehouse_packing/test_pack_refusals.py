"""What a pack refuses: a pick list that does not exist, one done or cancelled, one not confirmed yet; more than is
picked and not packed; an item or a lot that is not on the pick; and a package barcode another package has. Nothing
is written on a refusal."""
from __future__ import annotations

from packing_books import (approved, deliver, fresh, order, pack, packages, pick, picked, pick_row, refused,
                           slip)


def _pack(number: str, *lines_: tuple[str, str], **fields) -> dict:
    return {"pick": number, "lines": [{"item": i, "quantity": q} for i, q in lines_], **fields}


def test_a_pack_above_the_picked_rest_is_refused(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"), short=[{"item": "Widget", "quantity": "5"}])
    over = refused(b, "pack_pick", _pack(number, ("Widget", "26")))
    assert over.code == "pack_exceeds_pick"
    assert over.args[0] == ("Pick list PK-2026-00001 has only 25 unit of Widget picked and not packed yet; 26 can't "
                            "be packed.")
    assert (over.data["rest"], over.data["asked"]) == ("25", "26")
    pack(b, number, ("Widget", "20"))
    over = refused(b, "pack_pick", _pack(number, ("Widget", "6")))
    assert over.code == "pack_exceeds_pick" and over.data["rest"] == "5"
    # the same item twice on one card counts once against the rest
    assert refused(b, "pack_pick", _pack(number, ("Widget", "3"), ("Widget", "3"))).code == "pack_exceeds_pick"
    assert [p["number"] for p in packages(b)] == ["PKG-2026-00001"]


def test_a_pack_of_a_done_pick_is_refused(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "20"))
    deliver(b, "SO-2026-00001", pick=number)
    assert pick_row(b, number)["status"] == "done"
    done = refused(b, "pack_pick", _pack(number, ("Widget", "20")))
    assert done.code == "pick_already_done" and number in done.args[0]
    assert packages(b) == []


def test_a_pack_of_a_cancelled_or_unknown_or_unconfirmed_pick_is_refused(engine):
    b = fresh(engine)
    assert refused(b, "pack_pick", _pack("PK-2026-00009", ("Widget", "1"))).code == "pick_unknown"
    number = pick(b, order(b, "Hooli", ("Widget", "10")))[1].data["number"]
    early = refused(b, "pack_pick", _pack(number, ("Widget", "10")))
    assert early.code == "pack_exceeds_pick"
    assert early.args[0] == ("Pick list PK-2026-00001 is not confirmed yet, so nothing on it is picked to pack: "
                             "confirm what was picked first.")
    approved(b, "cancel_pick_list", pick=number)
    assert refused(b, "pack_pick", _pack(number, ("Widget", "10"))).code == "pick_cancelled"
    assert packages(b) == []


def test_an_item_not_on_the_pick_is_refused(engine):
    b = fresh(engine)
    b.item("Gizmo", "60.00")
    number = picked(b, "Initech", ("Widget", "10"))
    other = refused(b, "pack_pick", _pack(number, ("Gizmo", "1")))
    assert other.code == "pack_not_on_pick"
    assert other.args[0] == "Pick list PK-2026-00001 has no Gizmo to pack."
    lot = refused(b, "pack_pick", {**_pack(number, ("Widget", "1")), "lines": [
        {"item": "Widget", "quantity": "1", "lot": "L-1"}]})
    assert lot.code == "pack_not_on_pick" and lot.args[0] == "Pick list PK-2026-00001 has no Widget in lot L-1 to pack."


def test_a_package_barcode_another_package_has_is_refused(engine):
    b = fresh(engine)
    first = picked(b, "Acme Corporation", ("Widget", "10"))
    pack(b, first, ("Widget", "10"), barcode="BOX-1")
    second = picked(b, "Hooli", ("Widget", "10"))
    taken = refused(b, "pack_pick", _pack(second, ("Widget", "10"), barcode=" BOX-1 "))
    assert taken.code == "barcode_exists"
    assert taken.args[0] == "BOX-1 is already the barcode of package PKG-2026-00001."
    # a code is exact text: another case is another code
    _, out = pack(b, second, ("Widget", "10"), barcode="box-1")
    assert out.data == {"number": "PKG-2026-00002"}
    assert [(p["number"], p["barcode"]) for p in packages(b)] == [("PKG-2026-00001", "BOX-1"),
                                                                    ("PKG-2026-00002", "box-1")]
    assert slip(b, second).data == {"pick": second, "count": 1}
