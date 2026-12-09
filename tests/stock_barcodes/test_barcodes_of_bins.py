"""A bin's own barcode, through the door: add_barcode names an item, or a bin and its warehouse.

The books: Main Warehouse with bins A-01 and B-01, Back Store with bin C-01, and 10 Hex Bolt received into Main
Warehouse from Elm Bearing Foundry. LBL-A01 is the label code stuck on bin A-01.

Covers the bin's card and its commit, the one-target rule, the bin field's length and its reserved word, a code
that is already a bin's code or another owner's barcode, bin codes that would take a bin barcode's scans, a bin's
code scanned where an item is expected (every scan way in refuses it as a mismatch), and the bin fields that read a
bin barcode after the bin codes.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import call_service
from erpclaw_stock import barcodes, bins
from erpclaw_stock import tables as t

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Hex Bolt"
MAIN = "Main Warehouse"
BACK = "Back Store"
LABEL = "LBL-A01"
NOT_AN_ITEM = f"Scan {LABEL} is bin A-01 of {MAIN}, not an item."
TARGET = "Name an item, or a bin and its warehouse, not both."


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


def _refused(eng, owner, action, fields) -> dict:
    out = door.act(eng, action, fields, owner)
    assert out["kind"] == "refusal", out
    return out


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _posted(eng, owner, "set_up_company", {
            "name": "Bin Label Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_item", {"name": ITEM, "unit": "each", "price": "10.00", "kind": "stock",
                                         "valuation_method": "fifo", "warehouse": MAIN})
        _posted(eng, owner, "add_warehouse", {"name": BACK})
        _posted(eng, owner, "switch_on_plugin", {"plugin": "warehouse"})
        for warehouse, code in ((MAIN, "A-01"), (MAIN, "B-01"), (BACK, "C-01")):
            _posted(eng, owner, "add_bin", {"warehouse": warehouse, "code": code})
        _posted(eng, owner, "record_goods_received", {
            "supplier": SUPPLIER, "settlement": "still_owed", "warehouse": MAIN,
            "lines": [{"item": ITEM, "quantity": "10", "rate": "6.00"}]})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def labelled(books):
    """The books with LBL-A01 stuck on bin A-01 by card."""
    eng, owner = books
    _posted(eng, owner, "add_barcode", {"code": LABEL, "bin": "A-01", "warehouse": MAIN})
    return eng, owner


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _company(eng) -> str:
    with eng.connect() as conn:
        return conn.execute(select(t.warehouse.c.company_id).where(t.warehouse.c.name == MAIN)).scalar_one()


def _bin_id(eng, code: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(t.bin.c.id).where(t.bin.c.code == code)).scalar_one()


def _warehouse_id(eng, name: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(t.warehouse.c.id).where(t.warehouse.c.name == name)).scalar_one()


def _code_row(eng, code: str):
    with eng.connect() as conn:
        return conn.execute(select(t.barcode).where(t.barcode.c.code == code)).mappings().one_or_none()


def _stuck(eng, code: str, bin_code: str) -> None:
    """A bin barcode written as older books may hold it, past the checks a card makes."""
    with eng.begin() as conn:
        conn.execute(t.barcode.insert().values(id=new_id(), company_id=_company(eng), code=code, kind="plain",
                                               bin_id=_bin_id(eng, bin_code), created_at=datetime.now(timezone.utc)))


def _bin_held(eng, bin_code: str) -> str:
    with eng.connect() as conn:
        qty = conn.execute(select(t.bin_stock.c.qty).where(
            t.bin_stock.c.bin_id == _bin_id(eng, bin_code))).scalar_one_or_none()
    return "0" if qty is None else format(qty.normalize(), "f")


# ---------------------------------------------------------------- the bin's card and its commit


def test_a_bin_gets_its_barcode_by_card(books):
    eng, owner = books
    card = door.act(eng, "add_barcode", {"code": LABEL, "bin": "A-01", "warehouse": MAIN}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Add a barcode"
    rows = _rows(card)
    assert rows["Barcode"]["value"] == f"{LABEL} (plain) for bin A-01 in {MAIN}"
    assert "Item" not in rows and "Unit" not in rows
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == f"Added barcode {LABEL} to bin A-01 in {MAIN}."
    assert posted["data"] == {"code": LABEL, "bin": f"bin A-01 in {MAIN}"}
    assert posted["ledger"] == []
    row = _code_row(eng, LABEL)
    assert (row["bin_id"], row["item_id"], row["unit"], row["kind"]) == (_bin_id(eng, "A-01"), None, None, "plain")


def test_the_bin_field_takes_the_bin_code_by_its_text(books):
    eng, owner = books
    _, posted = _posted(eng, owner, "add_barcode", {"code": LABEL, "bin": " a-01 ", "warehouse": MAIN})
    assert posted["text"] == f"Added barcode {LABEL} to bin A-01 in {MAIN}."
    assert _code_row(eng, LABEL)["bin_id"] == _bin_id(eng, "A-01")


def test_the_card_binds_the_bin_so_a_rename_before_the_commit_is_caught(books):
    eng, owner = books
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=_company(eng))
        rows = barcodes.read_set_add_barcode(
            ctx, barcodes.AddBarcode(code=LABEL, bin="A-01", warehouse=MAIN))
    assert ("stock_bin", _bin_id(eng, "A-01")) in rows
    card = door.act(eng, "add_barcode", {"code": LABEL, "bin": "A-01", "warehouse": MAIN}, owner)
    assert card["kind"] == "card", card
    _posted(eng, owner, "rename_bin", {"warehouse": MAIN, "bin": "A-01", "code": "A-09"})
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] != "posted", out
    assert _code_row(eng, LABEL) is None


def test_an_item_code_keeps_its_card_and_its_words(books):
    eng, owner = books
    card, posted = _posted(eng, owner, "add_barcode", {"code": "HB-1", "item": ITEM})
    assert [(r["label"], r["value"]) for r in card["rows"] if r["label"] in ("Barcode", "Item")] == [
        ("Barcode", "HB-1 (plain)"), ("Item", ITEM)]
    assert posted["text"] == f"Added barcode HB-1 to {ITEM}."
    assert posted["data"] == {"code": "HB-1", "item": ITEM}


# ---------------------------------------------------------------- one target


@pytest.mark.parametrize("fields", [
    {"item": ITEM, "bin": "A-01", "warehouse": MAIN},
    {},
    {"bin": "A-01"},
    {"warehouse": MAIN},
    {"item": ITEM, "warehouse": MAIN},
    {"item": ITEM, "bin": "A-01"},
])
def test_an_item_or_a_bin_and_its_warehouse_not_both(books, fields):
    eng, owner = books
    out = _refused(eng, owner, "add_barcode", {"code": LABEL, **fields})
    assert out["code"] == "barcode_target"
    assert out["text"] == TARGET
    assert _code_row(eng, LABEL) is None


def test_a_bin_code_has_no_unit(books):
    eng, owner = books
    out = _refused(eng, owner, "add_barcode", {"code": LABEL, "bin": "A-01", "warehouse": MAIN, "unit": "each"})
    assert (out["code"], out["text"]) == ("barcode_target", "A bin's barcode has no unit.")


def test_a_bin_code_over_forty_characters_is_refused_in_its_own_words(books):
    eng, owner = books
    long = "L" * 41
    out = _refused(eng, owner, "add_barcode", {"code": long, "bin": "A-01", "warehouse": MAIN})
    assert out["code"] == "bin_code_long"
    assert out["text"] == f"A bin's barcode has at most 40 characters, as a bin field reads no more; {long} has 41."
    _posted(eng, owner, "add_barcode", {"code": "L" * 40, "bin": "A-01", "warehouse": MAIN})
    _posted(eng, owner, "add_barcode", {"code": long, "item": ITEM})  # an item code keeps its 64 characters


@pytest.mark.parametrize("code", ["unassigned", "Unassigned", "UNASSIGNED", " unassigned "])
def test_the_word_for_stock_in_no_bin_is_no_bin_code(books, code):
    eng, owner = books
    out = _refused(eng, owner, "add_barcode", {"code": code, "bin": "A-01", "warehouse": MAIN})
    assert out["code"] == "bin_code_reserved"
    assert out["text"] == "unassigned is the word for stock in no bin. Choose another code."


def test_a_code_that_is_another_bins_code_is_refused_naming_that_bin(books):
    eng, owner = books
    for code in ("B-01", "b-01"):
        out = _refused(eng, owner, "add_barcode", {"code": code, "bin": "A-01", "warehouse": MAIN})
        assert out["code"] == "barcode_exists"
        assert out["text"] == f"{code} is already the code of bin B-01 in {MAIN}."
    # The bin's own code, and a code of a bin of another warehouse, name no other bin of Main Warehouse.
    _posted(eng, owner, "add_barcode", {"code": "A-01", "bin": "A-01", "warehouse": MAIN})
    _posted(eng, owner, "add_barcode", {"code": "C-01", "bin": "B-01", "warehouse": MAIN})


def test_a_code_already_used_names_its_owner(labelled):
    eng, owner = labelled
    _posted(eng, owner, "add_barcode", {"code": "HB-1", "item": ITEM})
    taken = [
        ({"code": "HB-1", "bin": "B-01", "warehouse": MAIN}, f"HB-1 is already the barcode of {ITEM}."),
        ({"code": LABEL, "bin": "B-01", "warehouse": MAIN}, f"{LABEL} is already the barcode of bin A-01 in {MAIN}."),
        ({"code": LABEL, "bin": "C-01", "warehouse": BACK}, f"{LABEL} is already the barcode of bin A-01 in {MAIN}."),
        ({"code": LABEL, "item": ITEM}, f"{LABEL} is already the barcode of bin A-01 in {MAIN}."),
        ({"code": "HB-1", "item": ITEM}, f"HB-1 is already the barcode of {ITEM}."),
    ]
    for fields, text in taken:
        out = _refused(eng, owner, "add_barcode", fields)
        assert (out["code"], out["text"]) == ("barcode_exists", text), fields


def test_a_bin_code_is_removed_as_today(labelled):
    eng, owner = labelled
    card, posted = _posted(eng, owner, "remove_barcode", {"code": LABEL})
    assert _rows(card)["Bin"]["value"] == f"bin A-01 in {MAIN}"
    assert posted["text"] == f"Removed barcode {LABEL} from bin A-01 in {MAIN}."
    assert _code_row(eng, LABEL) is None


# ---------------------------------------------------------------- bin codes that would take a bin barcode's scans


@pytest.mark.parametrize("code", [LABEL, "lbl-a01"])
def test_a_new_bin_cannot_take_a_bin_barcode_of_its_warehouse(labelled, code):
    eng, owner = labelled
    out = _refused(eng, owner, "add_bin", {"warehouse": MAIN, "code": code})
    assert out["code"] == "bin_exists"
    assert out["text"] == f"{LABEL} is the barcode of bin A-01 in {MAIN}. Choose another code."
    _posted(eng, owner, "add_bin", {"warehouse": BACK, "code": code})  # another warehouse's bin fields never read it


def test_a_renamed_bin_cannot_take_another_bins_barcode(labelled):
    eng, owner = labelled
    out = _refused(eng, owner, "rename_bin", {"warehouse": MAIN, "bin": "B-01", "code": LABEL})
    assert out["code"] == "bin_exists"
    assert out["text"] == f"{LABEL} is the barcode of bin A-01 in {MAIN}. Choose another code."
    # The bin may take its own barcode as its code: a scan of the label still names it.
    _posted(eng, owner, "rename_bin", {"warehouse": MAIN, "bin": "A-01", "code": LABEL})


# ---------------------------------------------------------------- a bin's code where an item is expected


def test_the_lookup_refuses_a_bin_code_as_no_item(labelled):
    eng, _ = labelled
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=_company(eng))
        with pytest.raises(Refusal) as found:
            barcodes.resolve_barcode(ctx, f" {LABEL} ")
        assert (found.value.code, found.value.message) == ("scan_mismatch", NOT_AN_ITEM)
        assert "field" not in found.value.data
        with pytest.raises(Refusal) as line:
            barcodes.scan_line(ctx, LABEL, None, None, "lines.0.scan")
        assert (line.value.code, line.value.message) == ("scan_mismatch", NOT_AN_ITEM)
        assert line.value.data["field"] == "lines.0.scan"
        # Pick and pack scans keep reading the bin through the other plugins' lookup.
        out = call_service(ctx, "warehouse", "stock.resolve_barcode", {"text": LABEL})
        assert out["item"] is None and out["bin"]["code"] == "A-01"


@pytest.mark.parametrize("line", [{}, {"item": ITEM}, {"item": ITEM, "unit": "each"}])
def test_goods_received_refuse_a_bin_code(labelled, line):
    eng, owner = labelled
    out = _refused(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "settlement": "still_owed", "warehouse": MAIN,
        "lines": [{"scan": LABEL, "quantity": "1", "rate": "6.00", **line}]})
    assert (out["code"], out["text"]) == ("scan_mismatch", NOT_AN_ITEM)


@pytest.mark.parametrize("named", [{}, {"item": ITEM}])
def test_a_write_off_refuses_a_bin_code(labelled, named):
    eng, owner = labelled
    out = _refused(eng, owner, "write_off_stock", {"scan": LABEL, "quantity": "1", "warehouse": MAIN,
                                                   "reason": "damaged", **named})
    assert (out["code"], out["text"]) == ("scan_mismatch", NOT_AN_ITEM)


@pytest.mark.parametrize("named", [{}, {"item": ITEM}])
def test_a_stock_count_refuses_a_bin_code(labelled, named):
    eng, owner = labelled
    out = _refused(eng, owner, "record_stock_count", {
        "lines": [{"scan": LABEL, "counted": "10", "warehouse": MAIN, **named}]})
    assert (out["code"], out["text"]) == ("scan_mismatch", NOT_AN_ITEM)


@pytest.mark.parametrize("named", [{}, {"item": ITEM}])
def test_a_count_sheet_refuses_a_bin_code(labelled, named):
    eng, owner = labelled
    _, planned = _posted(eng, owner, "plan_stock_count", {"warehouse": MAIN})
    out = _refused(eng, owner, "record_count_sheet", {
        "plan": planned["data"]["number"], "lines": [{"scan": LABEL, "quantity": "10", **named}]})
    assert (out["code"], out["text"]) == ("scan_mismatch", NOT_AN_ITEM)


def test_a_supplier_return_refuses_a_bin_code(labelled):
    eng, owner = labelled
    _, made = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20", "lines": [{"item": ITEM, "quantity": "4", "rate": "6.00"}]})
    _, got = _posted(eng, owner, "receive_purchase_order", {
        "order": made["data"]["number"], "warehouse": MAIN, "lines": [{"item": ITEM, "received": "4"}]})
    out = _refused(eng, owner, "return_to_supplier", {
        "receipt": got["data"]["number"], "lines": [{"item": ITEM, "quantity": "1", "scan": LABEL}]})
    assert (out["code"], out["text"]) == ("scan_mismatch", NOT_AN_ITEM)


# ---------------------------------------------------------------- a bin barcode in a bin field


def test_a_bin_field_reads_a_bin_barcode(labelled):
    eng, owner = labelled
    card, _ = _posted(eng, owner, "move_between_bins", {"warehouse": MAIN, "item": ITEM, "quantity": "4",
                                                        "to_bin": LABEL})
    assert _bin_held(eng, "A-01") == "4"
    _posted(eng, owner, "write_off_stock", {"item": ITEM, "quantity": "1", "warehouse": MAIN, "bin": LABEL,
                                            "reason": "damaged"})
    assert _bin_held(eng, "A-01") == "3"


def test_a_bin_barcode_of_another_warehouse_is_no_bin_here(labelled):
    eng, owner = labelled
    _posted(eng, owner, "add_barcode", {"code": "LBL-C01", "bin": "C-01", "warehouse": BACK})
    out = _refused(eng, owner, "move_between_bins", {"warehouse": MAIN, "item": ITEM, "quantity": "1",
                                                     "to_bin": "LBL-C01"})
    assert out["code"] == "bin_unknown"
    assert out["text"] == f"{MAIN} has no bin LBL-C01. Its bins are A-01, B-01."


def test_a_bin_barcode_matches_exactly(labelled):
    eng, owner = labelled
    out = _refused(eng, owner, "move_between_bins", {"warehouse": MAIN, "item": ITEM, "quantity": "1",
                                                     "to_bin": "lbl-a01"})
    assert out["code"] == "bin_unknown"


def test_bin_codes_come_before_bin_barcodes(books):
    eng, _ = books
    _stuck(eng, "B-01", "A-01")  # a barcode of A-01 that is B-01's code exactly
    _stuck(eng, "b-02", "A-01")
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=_company(eng))
        main = _warehouse_id(eng, MAIN)
        assert bins.find_bin(ctx, main, "B-01")["code"] == "B-01"
        assert bins.find_bin(ctx, main, "b-01")["code"] == "B-01"
        assert bins.find_bin(ctx, main, "b-02")["code"] == "A-01"
        with pytest.raises(Refusal) as other:
            bins.find_bin(ctx, _warehouse_id(eng, BACK), "b-02")
        assert other.value.code == "bin_unknown"
