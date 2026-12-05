"""The pick list on the documents hub: by its number in text, HTML and PDF, with each line's item, bin, lot, serial and
quantities; a pick with lots and bins; a cancelled list keeps its document, marked; any other number is no pick
list."""
from __future__ import annotations

import json

import pytest

from erpclaw_core.common import Refusal
from erpclaw_core.db import read_only
from erpclaw_warehouse import documents

from warehouse_document_books import (approved, binned, company_name, confirm, deliver, forms, model, order, pick,
                                      pick_day, receive_goods, tracked_item)

COLUMNS = ["Item", "Bin", "Lot", "Serial", "To pick", "Picked", "Unit"]
NO_PICKER = "Picker: ____________________"


def test_a_pick_list_by_its_number_in_text_html_and_pdf(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "30"))
    pick(b, number)

    found, text, page, (pdf, inputs) = forms(b, "pk-2026-00001")  # the number as the owner said it
    day = pick_day(b, "PK-2026-00001")
    assert (found.kind, found.title, found.number, found.date, found.file_word, found.template) == (
        "pick_list", "Pick list", "PK-2026-00001", day, "Pick-List", "warehouse-pick-list/1")
    references = [f"PK-2026-00001, dated {day:%d %b %Y}, for order SO-2026-00001.", "Warehouse: Main Warehouse.",
                  "Status: open.", NO_PICKER]
    assert found.references == references
    assert [c.title for c in found.table.columns] == COLUMNS
    rows = [{"item": "Widget", "bin": "A-01", "to_pick": "30", "picked": "0", "unit": "unit"}]
    assert found.table.rows == rows
    assert (found.mark, found.parties, found.lines, found.money, found.link, found.closing) == (
        None, [], None, None, None, False)

    assert text == " ".join(["Pick list.", f"{company_name(b)}.", *references,
                             "Item Widget; Bin A-01; To pick 30; Picked 0; Unit unit."])
    assert "<title>Pick list PK-2026-00001</title>" in page
    assert ("<tr><td>Widget</td><td>A-01</td><td></td><td></td><td class=\"n\">30</td><td class=\"n\">0</td>"
            "<td>unit</td></tr>") in page
    assert pdf.startswith(b"%PDF-") and inputs["template"] == "warehouse-pick-list/1"
    assert json.loads(inputs["document"])["model"]["table"]["rows"] == rows

    confirm(b, "PK-2026-00001")
    picked = model(b, "PK-2026-00001")
    assert picked.references[2] == "Status: picked."
    assert picked.table.rows == [{"item": "Widget", "bin": "A-01", "to_pick": "30", "picked": "30", "unit": "unit"}]


def test_a_pick_with_lots_and_bins(engine):
    b = binned(engine)
    tracked_item(b, "Glass Jar", lot_tracked=True)
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-2", expiry="2027-06-30")
    receive_goods(b, "Glass Jar", "40", "5.00", lot="E-1", expiry="2027-01-31")
    approved(b, "add_bin", warehouse="Main Warehouse", code="B-02")
    approved(b, "move_between_bins", warehouse="Main Warehouse", item="Glass Jar", quantity="30", to_bin="B-02")
    tracked_item(b, "Pump", serial_tracked=True)
    receive_goods(b, "Pump", "3", "100.00", first_serial="P-101", serial_count=3)
    number = order(b, "Initech", ("Widget", "5"), ("Glass Jar", "50"), ("Pump", "1"))
    pick(b, number)  # the bins in code order, the stock in no bin last; the sooner expiry first

    found, text, page, _ = forms(b, "PK-2026-00001")
    assert found.table.rows == [
        {"item": "Widget", "bin": "A-01", "to_pick": "5", "picked": "0", "unit": "unit"},
        {"item": "Glass Jar", "bin": "B-02", "lot": "E-1", "to_pick": "30", "picked": "0", "unit": "each"},
        {"item": "Glass Jar", "bin": "unassigned", "lot": "E-1", "to_pick": "10", "picked": "0", "unit": "each"},
        {"item": "Glass Jar", "bin": "unassigned", "lot": "E-2", "to_pick": "10", "picked": "0", "unit": "each"},
        {"item": "Pump", "bin": "unassigned", "serial": "P-101", "to_pick": "1", "picked": "0", "unit": "each"}]
    assert "Item Glass Jar; Bin B-02; Lot E-1; To pick 30; Picked 0; Unit each." in text
    assert "Item Pump; Bin unassigned; Serial P-101; To pick 1; Picked 0; Unit each." in text
    assert "<td>Glass Jar</td><td>B-02</td><td>E-1</td><td></td>" in page

    confirm(b, "PK-2026-00001")
    deliver(b, number, pick="PK-2026-00001")  # all 40 of lot E-1 leave; 30 of E-2 stay
    done = model(b, "PK-2026-00001")
    assert done.references[2] == "Status: done." and done.mark is None
    assert [(r["bin"], r.get("lot"), r["picked"]) for r in done.table.rows] == [
        ("A-01", None, "5"), ("B-02", "no longer on hand", "30"), ("unassigned", "no longer on hand", "10"),
        ("unassigned", "E-2", "10"), ("unassigned", None, "1")]


def test_a_cancelled_pick_list_keeps_its_document_marked(engine):
    b = binned(engine)
    number = order(b, "Hooli", ("Widget", "12"))
    pick(b, number)
    approved(b, "cancel_pick_list", pick="PK-2026-00001")

    found, text, page, _ = forms(b, "PK-2026-00001")
    assert found.mark == "Cancelled" and found.references[2] == "Status: cancelled."
    assert found.table.rows == [{"item": "Widget", "bin": "A-01", "to_pick": "12", "picked": "0", "unit": "unit"}]
    assert text.startswith("Pick list. Cancelled. ")
    assert "<h1>Pick list</h1><p>Cancelled</p>" in page


def test_any_other_number_is_no_pick_list(engine):
    b = binned(engine)
    number = order(b, "Acme Corporation", ("Widget", "3"))
    pick(b, number)
    for missing in ("PK-2026-00099", "PK-2025-00001"):
        with pytest.raises(Refusal) as caught:
            model(b, missing)
        assert caught.value.code == "document_unknown"
    with read_only(b.engine) as conn:
        with pytest.raises(Refusal) as caught:
            documents.pick_list_model(b.ctx(conn), documents.DocumentNumber(number="SO-2026-00001"))
    assert caught.value.code == "document_unknown" and "SO-2026-00001" in caught.value.args[0]
