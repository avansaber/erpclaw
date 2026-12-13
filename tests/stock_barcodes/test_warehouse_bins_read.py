"""A warehouse's bins through stock's read service: each bin with its barcodes, first added first, and the code
its label prints: the first barcode the bin lookup reads back to that bin, else the bin's own code."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import call_service
from erpclaw_stock import tables as t

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Hex Bolt"
MAIN = "Main Warehouse"
BACK = "Back Store"
LABEL = "LBL-A01"


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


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


def _company(eng) -> str:
    with eng.connect() as conn:
        return conn.execute(select(t.warehouse.c.company_id).where(t.warehouse.c.name == MAIN)).scalar_one()


def _bin_id(eng, code: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(t.bin.c.id).where(t.bin.c.code == code)).scalar_one()


def _warehouse_id(eng, name: str) -> str:
    with eng.connect() as conn:
        return conn.execute(select(t.warehouse.c.id).where(t.warehouse.c.name == name)).scalar_one()


def _stuck(eng, code: str, bin_code: str) -> None:
    """A bin barcode written as older books may hold it, past the checks a card makes."""
    with eng.begin() as conn:
        conn.execute(t.barcode.insert().values(id=new_id(), company_id=_company(eng), code=code, kind="plain",
                                               bin_id=_bin_id(eng, bin_code), created_at=datetime.now(timezone.utc)))


def _warehouse_bins(eng, name: str = MAIN) -> dict:
    """Stock's warehouse_bins answer for the named warehouse."""
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=_company(eng))
        return call_service(ctx, "warehouse", "stock.warehouse_bins",
                            {"warehouse": _warehouse_id(eng, name)})


def _bin(eng, name: str, code: str) -> dict:
    return next(b for b in _warehouse_bins(eng, name)["bins"] if b["code"] == code)


def test_a_warehouses_bins_with_their_barcodes_and_label_codes(labelled):
    eng, _ = labelled
    out = _warehouse_bins(eng)
    assert (out["warehouse"], out["warehouse_name"]) == (_warehouse_id(eng, MAIN), MAIN)
    assert out["bins"] == [
        {"bin": _bin_id(eng, "A-01"), "code": "A-01", "kind": "bin", "active": True,
         "barcodes": [LABEL], "label_code": LABEL},
        {"bin": _bin_id(eng, "B-01"), "code": "B-01", "kind": "bin", "active": True,
         "barcodes": [], "label_code": "B-01"}]
    back = _warehouse_bins(eng, BACK)
    assert (back["warehouse"], back["warehouse_name"]) == (_warehouse_id(eng, BACK), BACK)
    assert back["bins"] == [
        {"bin": _bin_id(eng, "C-01"), "code": "C-01", "kind": "bin", "active": True,
         "barcodes": [], "label_code": "C-01"}]


def test_a_stuck_code_of_another_bin_is_skipped_for_the_label(books):
    eng, owner = books
    _stuck(eng, "B-01", "A-01")
    _posted(eng, owner, "add_barcode", {"code": LABEL, "bin": "A-01", "warehouse": MAIN})
    found = _bin(eng, MAIN, "A-01")
    assert found["barcodes"] == ["B-01", LABEL]
    assert found["label_code"] == LABEL


def test_barcodes_are_first_added_first(books):
    eng, _ = books
    _stuck(eng, "ZZ-2", "B-01")
    _stuck(eng, "AA-1", "B-01")
    found = _bin(eng, MAIN, "B-01")
    assert found["barcodes"] == ["ZZ-2", "AA-1"]
    assert found["label_code"] == "ZZ-2"


def test_an_unknown_warehouse_is_refused(books):
    eng, _ = books
    with eng.connect() as conn:
        ctx = company_ctx(conn, company_id=_company(eng))
        with pytest.raises(Refusal) as caught:
            call_service(ctx, "warehouse", "stock.warehouse_bins", {"warehouse": new_id()})
    assert caught.value.code == "not_company_warehouse"
