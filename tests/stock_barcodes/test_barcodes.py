"""Barcodes on stock items, through the door on the demo books.

Covers the worked example (EAN-13 5901234123457 on Widget), the check digits,
the character sets, duplicates, box units, removal, and the scan resolver with
its line helper. Items and units are made through the door.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from erpclaw_core import door, masters
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_stock import barcodes

NOTHING = {"text": "Nothing is posted.", "amount": None}
WIDGET = "Widget"
CODE = "5901234123457"


def _post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(engine):
    owner = door.person(engine)
    for name in (WIDGET, "Nail"):
        _post(engine, owner, "add_item", {"name": name, "price": "12.00", "unit": "each",
                                          "kind": "stock", "valuation_method": "fifo"})
    _post(engine, owner, "add_item", {"name": "Fitting", "price": "5.00", "unit": "each"})
    _post(engine, owner, "add_unit", {"name": "box", "category": "each", "factor": "1000"})
    _post(engine, owner, "add_unit", {"name": "kg", "category": "mass", "factor": "1"})
    yield engine, owner


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _add(eng, owner, **fields):
    return _post(eng, owner, "add_barcode", fields)


def test_worked_example_add_ean13_on_widget(books):
    eng, owner = books
    before = snapshot(eng)
    card = door.act(eng, "add_barcode", {"code": CODE, "type": "EAN-13", "item": WIDGET}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Add a barcode"
    rows = _rows(card)
    assert rows["Barcode"]["value"] == f"{CODE} (EAN-13)"
    assert rows["Item"]["value"] == WIDGET
    assert "Unit" not in rows
    assert all(row["amounts"] == [] for row in card["rows"])
    assert card["books"] == [NOTHING]
    assert card.get("filled_in", []) == []
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == f"Added barcode {CODE} to {WIDGET}."
    assert posted["data"]["code"] == CODE
    assert posted["data"]["item"] == WIDGET
    assert posted["ledger"] == []
    with eng.connect() as conn:
        row = conn.execute(select(barcodes.barcode).where(
            barcodes.barcode.c.code == CODE)).mappings().one()
        assert row["kind"] == "EAN-13" and row["unit"] is None


def test_type_read_from_code_when_left_out(books):
    eng, owner = books
    card = door.act(eng, "add_barcode", {"code": CODE, "item": WIDGET}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Barcode"]["value"] == f"{CODE} (EAN-13)"
    assert card.get("filled_in", []) == [
        {"field": "type", "value": "EAN-13", "why": "read_from_code",
         "text": "EAN-13: read from the code."}]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


@pytest.mark.parametrize("code,kind", [
    ("5901234123457", "EAN-13"), ("96385074", "EAN-8"), ("036000291452", "UPC-A"),
    ("ABC-123", "plain"), ("widget-blue", "plain"),
])
def test_good_codes_add(books, code, kind):
    eng, owner = books
    fields = {"code": code, "item": WIDGET}
    if kind != "plain":
        fields["type"] = kind
    card, posted = _add(eng, owner, **fields)
    assert _rows(card)["Barcode"]["value"] == f"{code} ({kind})"
    assert posted["data"] == {"code": code, "item": WIDGET}


@pytest.mark.parametrize("code,kind,want", [
    ("5901234123458", "EAN-13", "7"),
    ("96385075", "EAN-8", "4"),
    ("036000291453", "UPC-A", "2"),
])
def test_bad_check_digit_refuses_with_expected(books, code, kind, want):
    eng, owner = books
    before = snapshot(eng)
    out = door.act(eng, "add_barcode", {"code": code, "type": kind, "item": WIDGET}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "barcode_bad_check"
    assert out["text"] == f"{code} is not a valid {kind} code: its check digit should be {want}."
    assert changes(before, snapshot(eng)) == {}


@pytest.mark.parametrize("code,kind", [
    ("590123412345", "EAN-13"), ("59012341234578", "EAN-13"), ("590123412345A", "EAN-13"),
    ("9638507", "EAN-8"), ("963850749", "EAN-8"), ("9638507A", "EAN-8"),
    ("03600029145", "UPC-A"), ("0360002914529", "UPC-A"), ("03600029145A", "UPC-A"),
    ("590123412345\u00b2", "EAN-13"),
])
def test_wrong_shape_refuses(books, code, kind):
    eng, owner = books
    out = door.act(eng, "add_barcode", {"code": code, "type": kind, "item": WIDGET}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "barcode_bad_check"


def test_code39_charset(books):
    eng, owner = books
    card, _ = _add(eng, owner, code="WIDGET 100 $.A", type="CODE-39", item=WIDGET)
    assert _rows(card)["Barcode"]["value"] == "WIDGET 100 $.A (CODE-39)"
    for bad in ("widget", "WIDGET*", "WID\tGET", "WIDGET#1"):
        out = door.act(eng, "add_barcode", {"code": bad, "type": "CODE-39", "item": "Nail"}, owner)
        assert out["kind"] == "refusal", (bad, out)
        assert out["code"] == "barcode_bad_chars"


def test_blank_and_control_refuse(books):
    eng, owner = books
    out = door.act(eng, "add_barcode", {"code": "   ", "item": WIDGET}, owner)
    assert out["kind"] == "refusal", out
    out = door.act(eng, "add_barcode", {"code": "AB\x07CD", "item": WIDGET}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "barcode_bad_chars"), out


def test_duplicate_code_refuses_with_owner(books):
    eng, owner = books
    _add(eng, owner, code=CODE, type="EAN-13", item=WIDGET)
    before = snapshot(eng)
    out = door.act(eng, "add_barcode", {"code": CODE, "type": "EAN-13", "item": "Nail"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "barcode_exists"
    assert out["text"] == f"{CODE} is already the barcode of {WIDGET}."
    assert changes(before, snapshot(eng)) == {}


def test_second_code_on_one_item(books):
    eng, owner = books
    _add(eng, owner, code=CODE, type="EAN-13", item=WIDGET)
    card, posted = _add(eng, owner, code="WIDGET-SUP-9", item=WIDGET)
    assert _rows(card)["Barcode"]["value"] == "WIDGET-SUP-9 (plain)"
    assert posted["data"] == {"code": "WIDGET-SUP-9", "item": WIDGET}
    with eng.connect() as conn:
        rows = list(conn.execute(select(barcodes.barcode.c.code).where(
            barcodes.barcode.c.company_id == conn.execute(
                select(m.company.c.id)).scalar_one())).scalars())
        assert sorted(rows) == sorted([CODE, "WIDGET-SUP-9"])


def test_service_item_refuses(books):
    eng, owner = books
    out = door.act(eng, "add_barcode", {"code": CODE, "type": "EAN-13", "item": "Fitting"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "item_not_stock"


def test_box_barcode_with_unit_shown(books):
    eng, owner = books
    card, posted = _add(eng, owner, code="BOX-W-1000", item=WIDGET, unit="box")
    assert _rows(card)["Unit"]["value"] == "box (1 box = 1000 each)"
    assert all(row["amounts"] == [] for row in card["rows"])
    assert posted["data"] == {"code": "BOX-W-1000", "item": WIDGET}
    with eng.connect() as conn:
        row = conn.execute(select(barcodes.barcode).where(
            barcodes.barcode.c.code == "BOX-W-1000")).mappings().one()
        assert row["unit"] == "box" and row["kind"] == "plain"


def test_box_unit_stored_by_its_name(books):
    eng, owner = books
    card, _ = _add(eng, owner, code="BOX-W-2000", item=WIDGET, unit="boxes")
    assert _rows(card)["Unit"]["value"] == "box (1 box = 1000 each)"
    with eng.connect() as conn:
        assert conn.execute(select(barcodes.barcode.c.unit).where(
            barcodes.barcode.c.code == "BOX-W-2000")).scalar_one() == "box"


def test_unknown_unit_refuses(books):
    eng, owner = books
    before = snapshot(eng)
    out = door.act(eng, "add_barcode", {"code": "BOX-W-1000", "item": WIDGET, "unit": "crate"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unit_unknown"
    assert changes(before, snapshot(eng)) == {}


def test_wrong_category_unit_refuses(books):
    eng, owner = books
    out = door.act(eng, "add_barcode", {"code": "BOX-W-1000", "item": WIDGET, "unit": "kg"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "unit_wrong_category"


def test_remove_barcode_card_and_delete(books):
    eng, owner = books
    _add(eng, owner, code=CODE, type="EAN-13", item=WIDGET)
    before = snapshot(eng)
    card = door.act(eng, "remove_barcode", {"code": CODE}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Remove a barcode"
    rows = _rows(card)
    assert rows["Barcode"]["value"] == f"{CODE} (EAN-13)"
    assert rows["Item"]["value"] == WIDGET
    assert card["books"] == [NOTHING]
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == f"Removed barcode {CODE} from {WIDGET}."
    assert posted["data"] == {"code": CODE, "item": WIDGET}
    with eng.connect() as conn:
        assert conn.execute(select(barcodes.barcode).where(
            barcodes.barcode.c.code == CODE)).first() is None


def test_remove_unknown_refuses(books):
    eng, owner = books
    before = snapshot(eng)
    out = door.act(eng, "remove_barcode", {"code": "NOPE-1"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "barcode_unknown"
    assert changes(before, snapshot(eng)) == {}


def test_resolve_barcode_exact_trimmed_and_unknown(books):
    eng, owner = books
    _add(eng, owner, code=CODE, type="EAN-13", item=WIDGET)
    _add(eng, owner, code="BOX-W-1000", item=WIDGET, unit="box")
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        found = barcodes.resolve_barcode(ctx, CODE)
        assert found["item"]["name"] == WIDGET and found["unit"] is None
        assert found["kind"] == "EAN-13"
        found = barcodes.resolve_barcode(ctx, "  BOX-W-1000\n")
        assert found["item"]["name"] == WIDGET and found["unit"] == "box"
        with pytest.raises(Refusal) as exc:
            barcodes.resolve_barcode(ctx, "123")
        assert exc.value.code == "scan_unknown"
        assert exc.value.message == "No barcode 123 is in these books."
        with pytest.raises(Refusal) as exc:
            barcodes.resolve_barcode(ctx, "box-w-1000")
        assert exc.value.code == "scan_unknown"


def test_scan_line_match_and_mismatch(books):
    eng, owner = books
    _add(eng, owner, code=CODE, type="EAN-13", item=WIDGET)
    _add(eng, owner, code="BOX-W-1000", item=WIDGET, unit="box")
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        widget = masters.find_item(ctx, WIDGET)
        nail = masters.find_item(ctx, "Nail")
        out = barcodes.scan_line(ctx, CODE, None, None, "lines.0.scan")
        assert out["item"]["name"] == WIDGET and out["unit"] is None
        out = barcodes.scan_line(ctx, CODE, widget, "each", "lines.0.scan")
        assert out["item"]["id"] == widget["id"] and out["unit"] == "each"
        out = barcodes.scan_line(ctx, "BOX-W-1000", widget, "box", "lines.0.scan")
        assert out["item"]["name"] == WIDGET and out["unit"] == "box"
        out = barcodes.scan_line(ctx, "BOX-W-1000", None, "boxes", "lines.0.scan")
        assert out["unit"] == "box"
        with pytest.raises(Refusal) as exc:
            barcodes.scan_line(ctx, CODE, nail, None, "lines.0.item")
        assert exc.value.code == "scan_mismatch"
        assert exc.value.message == f"Scan {CODE} is {WIDGET}, not Nail."
        assert exc.value.data.get("field") == "lines.0.item"
        with pytest.raises(Refusal) as exc:
            barcodes.scan_line(ctx, "BOX-W-1000", None, "each", "lines.0.unit")
        assert exc.value.code == "scan_mismatch"
        assert exc.value.message == "Scan BOX-W-1000 is in box, not each."
        assert exc.value.data.get("field") == "lines.0.unit"
        with pytest.raises(Refusal) as exc:
            barcodes.scan_line(ctx, CODE, None, "box", "lines.0.unit")
        assert exc.value.code == "scan_mismatch"
        with pytest.raises(Refusal) as exc:
            barcodes.scan_line(ctx, "NOPE-1", None, None, "lines.0.scan")
        assert exc.value.code == "scan_unknown"


def test_resolver_is_no_tool_and_no_service():
    import inspect

    assert inspect.isfunction(barcodes.resolve_barcode)
    assert inspect.isfunction(barcodes.scan_line)
    assert barcodes.SERVICES == []
    assert {c.name for c in barcodes.CONTRACTS} == {"add_barcode", "remove_barcode"}


def test_contracts_move_no_money_with_reasons():
    assert barcodes.ADD_BARCODE.moves_money is False
    assert barcodes.REMOVE_BARCODE.moves_money is False
    for contract in barcodes.CONTRACTS:
        reason = contract.no_date_reason["en"]
        assert len(reason) <= 120 and reason.endswith(".")
        assert not any(ch.isdigit() for ch in reason)
    assert barcodes.ADD_BARCODE.no_date_reason == {"en": "adding a barcode posts nothing."}
    assert barcodes.REMOVE_BARCODE.no_date_reason == {"en": "removing a barcode posts nothing."}
    assert barcodes.DECLARES["tool_areas"]["add_barcode"].area == "stock_setup"
    assert barcodes.DECLARES["tool_areas"]["add_barcode"].place == 70
    assert barcodes.DECLARES["tool_areas"]["remove_barcode"].place == 80


def test_offered_schemas_hold_text_only():
    for contract in barcodes.CONTRACTS:
        schema = contract.tool_schema()["function"]["parameters"]
        text = __import__("json").dumps(schema)
        assert '"number"' not in text
        props = schema.get("properties", {})
        assert props["code"]["type"] == "string"
        assert props["code"]["maxLength"] == 64
