"""The worked examples of packing: a confirmed pick packed into a box, closed, or with its own barcode and the kind
filled in; the card names each item with its quantity and posts nothing; the slip lists that box with its lines; the
stock figures do not change."""
from __future__ import annotations

from decimal import Decimal

from packing_books import (NOTHING, fresh, figures, ledger_lines, lines, pack, packages, picked, slip,
                           stock_figures)

FILLED_BOX = [{"field": "kind", "value": "box", "why": "default",
               "text": "box: you did not name a package, so the goods go in a box."}]


def test_a_confirmed_pick_packed_into_a_closed_box_and_its_slip(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"))
    before, stock = ledger_lines(b), stock_figures(b)

    shown, out = pack(b, number, ("Widget", "30"), kind="box", close=True)
    assert figures(shown) == {"Widget": ["30"]}
    assert lines(shown, "Pick list", "Package", "Widget") == [
        ["Pick list", "PK-2026-00001 for sales order SO-2026-00001 in Main Warehouse"],
        ["Package", "a new box, closed: the goods are in it"],
        ["Widget", "30 unit into this box; nothing picked is left to pack"]]
    assert shown.card["books"] == [NOTHING]
    assert "filled_in" not in shown.card  # the owner named the kind
    assert out.data == {"number": "PKG-2026-00001"}
    assert ledger_lines(b) == before  # packing posts nothing
    assert stock_figures(b) == stock  # and changes no stock figure
    shown_stock = [a for a in stock if a[2] != "0"]  # the worked example leaves out the zero reserved
    # The stock read also gives the quantity on open sales orders (the 30 of the order that was picked) and the
    # quantity free after them, after the available quantity, as its text does.
    assert shown_stock == [
        ("on_hand", "Widget @ Main Warehouse", "100"), ("available", "Widget @ Main Warehouse", "100"),
        ("on_orders", "Widget @ Main Warehouse", "30"), ("free_after_orders", "Widget @ Main Warehouse", "70"),
        ("value", "Widget @ Main Warehouse", "1200.00"), ("on_hand", "TOTAL", "100"), ("value", "TOTAL", "1200.00"),
        ("average_cost", "TOTAL", "12.00")]
    assert b.head("Widget", "Main Warehouse") == (Decimal(100), Decimal("1200.00"))

    got = slip(b, number)
    assert got.data == {"pick": "PK-2026-00001", "count": 1}
    assert [(a.what, a.of, a.value) for a in got.amounts] == [("packed", "PKG-2026-00001 | Widget", "30")]
    assert got.text.splitlines()[1] == "PKG-2026-00001 (box, closed): 30 unit of Widget"
    [box] = packages(b)
    assert (box["kind"], box["status"], box["barcode"]) == ("box", "closed", None)


def test_a_box_with_its_own_barcode_and_the_kind_filled_in(engine):
    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "10"))
    before = ledger_lines(b)

    shown, out = pack(b, number, ("Widget", "10"), barcode="BOX-1")
    assert figures(shown) == {"Widget": ["10"]}
    assert lines(shown, "Package") == [["Package", "a new box with barcode BOX-1, left open"]]
    assert shown.card["filled_in"] == FILLED_BOX
    assert shown.card["books"] == [NOTHING]
    assert out.data == {"number": "PKG-2026-00001"}
    assert ledger_lines(b) == before

    got = slip(b, "pk-2026-00001")
    assert got.data == {"pick": "PK-2026-00001", "count": 1}
    assert [(a.what, a.of, a.value) for a in got.amounts] == [("packed", "PKG-2026-00001 | Widget", "10")]
    assert "PKG-2026-00001 (box, barcode BOX-1, open): 10 unit of Widget" in got.text.splitlines()
    [box] = packages(b)
    assert (box["kind"], box["status"], box["barcode"]) == ("box", "open", "BOX-1")


def test_the_slip_of_a_pick_with_nothing_packed(engine):
    b = fresh(engine)
    number = picked(b, "Hooli", ("Widget", "5"))
    got = slip(b, number)
    assert got.data == {"pick": "PK-2026-00001", "count": 0} and got.amounts == []
    assert got.text.splitlines() == [
        "Packing slip of pick list PK-2026-00001 for sales order SO-2026-00001 in Main Warehouse, picked.",
        "Nothing is packed yet."]


def test_the_slip_of_two_packages_passes_the_check_of_its_contract(engine):
    """The read's own answer, as the door would check it: each package's quantity in the text, in package order."""
    from erpclaw_core.contracts import check_answer
    from erpclaw_warehouse import packing

    b = fresh(engine)
    number = picked(b, "Acme Corporation", ("Widget", "30"))
    pack(b, number, ("Widget", "20"), kind="box", close=True)
    pack(b, number, ("Widget", "10"), kind="pallet")
    crossed = check_answer(packing.GET_PACKING_SLIP, slip(b, number))
    assert [(a["what"], a["of"], a["value"]) for a in crossed] == [
        ("packed", "PKG-2026-00001 | Widget", "20"), ("packed", "PKG-2026-00002 | Widget", "10")]
