"""The packing slip on the documents hub: any package number of a pick list opens the slip of that list, in text, HTML
and PDF, headed by that package; it lists every package with its kind, state and barcode and what it holds, as the
packing slip read does; a cancelled list's slip is marked; any other number is no slip."""
from __future__ import annotations

import json

import pytest

from erpclaw_core.common import Refusal
from erpclaw_core.db import read_only
from erpclaw_warehouse import documents

from warehouse_document_books import (amounts, approved, binned, company_name, forms, model, pack, package_day,
                                      picked, receive_goods, slip, tracked_item)

COLUMNS = ["Package", "Kind", "State", "Barcode", "Item", "Lot", "Quantity", "Unit"]
NO_PICKER = "Picker: ____________________"


def two_packages(engine):
    """A confirmed pick of 20 Widget from bin A-01 and 50 Glass Jar from lots E-1 (40) and E-2 (10), packed into a
    closed box with its barcode (the jars) and an open pallet (the widgets)."""
    b = binned(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-2", expiry="2027-06-30")
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-1", expiry="2027-01-31")
    number = picked(b, "Initech", ("Widget", "20"), ("Glass Jar", "50"))
    pack(b, number, ("Glass Jar", "50"), barcode="CASE-1", close=True)
    pack(b, number, ("Widget", "20"), kind="pallet")
    return b, number


ROWS = [
    {"package": "PKG-2026-00001", "kind": "box", "state": "closed", "barcode": "CASE-1", "item": "Glass Jar",
     "lot": "E-1", "quantity": "40", "unit": "each"},
    {"package": "PKG-2026-00001", "kind": "box", "state": "closed", "barcode": "CASE-1", "item": "Glass Jar",
     "lot": "E-2", "quantity": "10", "unit": "each"},
    {"package": "PKG-2026-00002", "kind": "pallet", "state": "open", "item": "Widget", "quantity": "20",
     "unit": "unit"}]


def test_a_slip_with_two_packages_by_either_package_number(engine):
    b, number = two_packages(engine)

    first, text, page, (pdf, inputs) = forms(b, "PKG-2026-00001")
    day = package_day(b, "PKG-2026-00001")
    assert (first.kind, first.title, first.number, first.date, first.file_word, first.template) == (
        "packing_slip", "Packing slip", "PKG-2026-00001", day, "Packing-Slip", "warehouse-packing-slip/1")
    references = [f"PKG-2026-00001, dated {day:%d %b %Y}: package 1 of 2 of pick list PK-2026-00001, for order "
                  f"SO-2026-00001.", "Warehouse: Main Warehouse.", NO_PICKER]
    assert first.references == references
    assert [c.title for c in first.table.columns] == COLUMNS
    assert first.table.rows == ROWS
    assert (first.mark, first.parties, first.lines, first.money, first.link, first.closing) == (
        None, [], None, None, None, False)

    assert text == " ".join([
        "Packing slip.", f"{company_name(b)}.", *references,
        "Package PKG-2026-00001; Kind box; State closed; Barcode CASE-1; Item Glass Jar; Lot E-1; Quantity 40; "
        "Unit each.",
        "Package PKG-2026-00001; Kind box; State closed; Barcode CASE-1; Item Glass Jar; Lot E-2; Quantity 10; "
        "Unit each.",
        "Package PKG-2026-00002; Kind pallet; State open; Item Widget; Quantity 20; Unit unit."])
    assert "<title>Packing slip PKG-2026-00001</title>" in page
    assert ("<tr><td>PKG-2026-00002</td><td>pallet</td><td>open</td><td></td><td>Widget</td><td></td>"
            "<td class=\"n\">20</td><td>unit</td></tr>") in page
    assert pdf.startswith(b"%PDF-") and inputs["template"] == "warehouse-packing-slip/1"
    assert json.loads(inputs["document"])["model"]["table"]["rows"] == ROWS

    second = model(b, "pkg-2026-00002")  # the other package, as the owner said it
    assert second.number == "PKG-2026-00002" and second.table.rows == ROWS
    assert second.references[0] == (f"PKG-2026-00002, dated {package_day(b, 'PKG-2026-00002'):%d %b %Y}: package 2 "
                                    f"of 2 of pick list PK-2026-00001, for order SO-2026-00001.")


def test_the_slip_holds_what_the_packing_slip_read_shows(engine):
    b, number = two_packages(engine)
    rows = model(b, "PKG-2026-00002").table.rows
    shown = [(" | ".join([r["package"], r["item"], *([f"lot {r['lot']}"] if "lot" in r else [])]), r["quantity"])
             for r in rows]
    assert shown == [(of, value) for what, of, value in amounts(slip(b, number)) if what == "packed"]


def test_a_cancelled_pick_lists_slip_is_marked(engine):
    b = binned(engine)
    number = picked(b, "Hooli", ("Widget", "8"))
    pack(b, number, ("Widget", "8"))
    approved(b, "cancel_pick_list", pick=number)
    found = model(b, "PKG-2026-00001")
    assert found.mark == "Cancelled"
    assert found.table.rows == [{"package": "PKG-2026-00001", "kind": "box", "state": "open", "item": "Widget",
                                 "quantity": "8", "unit": "unit"}]


def test_any_other_number_is_no_slip(engine):
    b, number = two_packages(engine)
    with pytest.raises(Refusal) as caught:
        model(b, "PKG-2026-00099")
    assert caught.value.code == "document_unknown"
    with read_only(b.engine) as conn:
        with pytest.raises(Refusal) as caught:
            documents.packing_slip_model(b.ctx(conn), documents.DocumentNumber(number=number))
    assert caught.value.code == "document_unknown" and number in caught.value.args[0]
