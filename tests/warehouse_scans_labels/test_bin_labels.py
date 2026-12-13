"""Bin labels: the labels of a warehouse's bins, each printed with the first of its barcodes that the bin lookup
reads back to that bin, else its own code. A printed barcode is scanned on a pick; a printed code is read by the
bin fields only."""
from __future__ import annotations

import pytest

from scan_label_books import (amounts, approved, bin_code, binned, confirm, lines, order, pick, read, refused)

from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.documents import branding, render_pdf
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_warehouse import labels as lb

MAIN = "Main Warehouse"


def _bin_books(engine):
    """Main Warehouse with bin A-01 holding all 100 Widget and its label code LBL-A01, and an empty bin B-01."""
    b = binned(engine)
    approved(b, "add_bin", warehouse=MAIN, code="B-01")
    approved(b, "add_barcode", code="LBL-A01", bin="A-01", warehouse=MAIN)
    return b


def _label_refusal(b, **fields) -> Refusal:
    """The refusal the labels read raises for these fields."""
    contract = REGISTRY.contracts["get_labels"]
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        with pytest.raises(Refusal) as caught:
            contract.run(ctx, contract.input_model.model_validate(fields))
    return caught.value


def _found_bin(b, code: str) -> dict:
    """Stock's bin lookup answers this code in Main Warehouse."""
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        warehouses = call_service(ctx, "warehouse", "stock.list_warehouses", {})["warehouses"]
        wh = next(w for w in warehouses if w["name"] == MAIN)
        return call_service(ctx, "warehouse", "stock.find_bin", {"warehouse": wh["warehouse"], "code": code})


def test_labels_for_every_active_bin_of_a_warehouse(engine):
    b = _bin_books(engine)
    out = read(b, "get_labels", warehouse=MAIN)
    assert amounts(out) == [("label", " | LBL-A01 | A-01", "1"), ("label", " | B-01 | B-01", "1")]
    assert out.data == {"count": 2, "copies": 1, "warehouse": MAIN}
    assert "Labels for the bins of Main Warehouse." in out.text
    assert "Barcode LBL-A01; Bin A-01; Labels 1" in out.text
    assert "B-01 has no barcode, so its label prints its code: a bin field reads it, a pick or pack scan does not." \
        in out.text
    assert "A-01 has no barcode" not in out.text
    tripled = read(b, "get_labels", warehouse=MAIN, copies=3)
    assert amounts(tripled) == [("label", " | LBL-A01 | A-01", "3"), ("label", " | B-01 | B-01", "3")]
    assert tripled.data == {"count": 2, "copies": 3, "warehouse": MAIN}


def test_a_printed_code_finds_the_bin_it_was_printed_for(engine):
    b = _bin_books(engine)
    for _what, printed, _qty in amounts(read(b, "get_labels", warehouse=MAIN)):
        _item, code, row_bin = printed.split(" | ")
        assert _found_bin(b, code)["code"] == row_bin
    number = pick(b, order(b, "Acme Corporation", ("Widget", "10")))[1].data["number"]
    shown, done = confirm(b, number, scans=["LBL-A01"])
    assert lines(shown, "Scans") == [["Scans", "LBL-A01: bin A-01"]]
    assert done.data == {"number": number}


def test_a_barcode_that_is_another_bins_code_is_not_printed(engine):
    b = binned(engine)
    approved(b, "add_bin", warehouse=MAIN, code="B-01")
    bin_code(b, "B-01", "A-01")
    bin_code(b, "LBL-A01", "A-01")
    assert amounts(read(b, "get_labels", warehouse=MAIN)) == [
        ("label", " | LBL-A01 | A-01", "1"), ("label", " | B-01 | B-01", "1")]


def test_a_bin_whose_only_barcode_names_another_bin_prints_its_code(engine):
    b = binned(engine, "Code Label Co")
    approved(b, "add_bin", warehouse=MAIN, code="B-01")
    bin_code(b, "b-01", "A-01")
    out = read(b, "get_labels", warehouse=MAIN, bins=["A-01"])
    assert amounts(out) == [("label", " | A-01 | A-01", "1")]
    assert "A-01 has no barcode, so its label prints its code" in out.text


def test_named_bins_print_once_each_in_the_order_first_named(engine):
    b = _bin_books(engine)
    out = read(b, "get_labels", warehouse=MAIN, bins=["b-01", "LBL-A01", "B-01"])
    assert amounts(out) == [("label", " | B-01 | B-01", "1"), ("label", " | LBL-A01 | A-01", "1")]
    assert out.data == {"count": 2, "copies": 1, "warehouse": MAIN}


def test_an_unknown_named_bin_names_the_warehouses_bins(engine):
    b = _bin_books(engine)
    refusal = _label_refusal(b, warehouse=MAIN, bins=["Z-9"])
    assert refusal.code == "bin_unknown"
    assert refusal.message == "Main Warehouse has no bin Z-9. Its bins are A-01, B-01."


def test_an_inactive_bin_is_left_out_until_named(engine):
    b = _bin_books(engine)
    approved(b, "add_bin", warehouse=MAIN, code="C-01")
    approved(b, "rename_bin", warehouse=MAIN, bin="C-01", active=False)
    assert amounts(read(b, "get_labels", warehouse=MAIN)) == [
        ("label", " | LBL-A01 | A-01", "1"), ("label", " | B-01 | B-01", "1")]
    named = read(b, "get_labels", warehouse=MAIN, bins=["C-01"])
    assert amounts(named) == [("label", " | C-01 | C-01", "1")]
    assert named.data == {"count": 1, "copies": 1, "warehouse": MAIN}


def test_what_bin_labels_refuse(engine):
    b = _bin_books(engine)
    one_kind = [
        _label_refusal(b, warehouse=MAIN, item="Widget"),
        _label_refusal(b, warehouse=MAIN, receipt="GR-2026-00001"),
    ]
    for refusal in one_kind:
        assert refusal.code == "labels_one_kind"
        assert refusal.message == ("Print labels for a goods receipt or an item, or for the bins of a warehouse, "
                                   "not both.")
        assert refusal.data["field"] == "warehouse"
    need_wh = _label_refusal(b, bins=["A-01"])
    assert (need_wh.code, need_wh.message) == ("labels_need_warehouse", "Name the warehouse the bins are in.")
    assert need_wh.data["field"] == "warehouse"
    nothing = _label_refusal(b)
    assert (nothing.code, nothing.message) == (
        "labels_need_receipt_or_item", "Name the goods receipt, the item or the warehouse to print labels for.")
    nowhere = _label_refusal(b, warehouse="Nowhere")
    assert nowhere.code == "warehouse_unknown"
    assert "Main Warehouse" in nowhere.options
    approved(b, "add_warehouse", name="Back Store", account="1131")
    no_bins = _label_refusal(b, warehouse="Back Store")
    assert (no_bins.code, no_bins.message) == ("labels_no_bins", "Back Store has no bins yet.")
    approved(b, "add_warehouse", name="Side Store", account="1131")
    approved(b, "add_bin", warehouse="Side Store", code="D-01")
    approved(b, "rename_bin", warehouse="Side Store", bin="D-01", active=False)
    inactive = _label_refusal(b, warehouse="Side Store")
    assert (inactive.code, inactive.message) == ("labels_no_bins", "Side Store has no active bins.")


def test_the_bin_label_definition_renders_on_the_hub(engine):
    b = _bin_books(engine)
    with b.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=b.company)
        rows, receipt = lb.label_rows(ctx, lb.GetLabels(warehouse=MAIN))
        model = lb.label_document(ctx, rows, receipt, warehouse=MAIN)
        pdf, _ = render_pdf(model, branding(ctx))
    assert receipt is None
    assert model.references == ["Labels for the bins of Main Warehouse."]
    assert (model.kind, model.number, model.file_word) == ("labels", "LABELS", "Labels")
    assert model.table.rows == [{"item": "", "barcode": "LBL-A01", "bin": "A-01", "quantity": "1"},
                                {"item": "", "barcode": "B-01", "bin": "B-01", "quantity": "1"}]
    assert pdf.startswith(b"%PDF")


def test_a_printed_code_is_no_pick_scan(engine):
    b = _bin_books(engine)
    number = pick(b, order(b, "Acme Corporation", ("Widget", "10")))[1].data["number"]
    out = refused(b, "confirm_pick", {"pick": number, "scans": ["B-01"]})
    assert out.code == "scan_unknown"
