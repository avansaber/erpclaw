"""The bills export takes supplier credits off what a bill owes.

A credit dated after the export end date does not count yet. The bill
keeps its own status in both cases.
"""
from __future__ import annotations

import csv
import io
import zipfile

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

ORDER_DAY = "2026-11-01"
TODAY = "2026-11-15"
SUPPLIER = "City Power"
ITEM = "Freight"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", ORDER_DAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Bills Export Credits Co", "currency": "USD", "fiscal_year_start_month": 1,
            "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {
            "name": ITEM, "price": "100.00", "unit": "each", "kind": "service"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _order_and_bill(eng, owner) -> str:
    order = _approve(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": "10", "rate": "100.00",
                   "account": "Electricity"}]})["data"]["number"]
    return _approve(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "10", "order": order}]})["data"]["number"]


def _export_rows(eng, owner, fields):
    read = door.act(eng, "export_books", fields, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        body = zf.read("bills.csv").decode("utf-8")
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["number", "supplier", "bill_date", "due_date", "currency",
                       "total", "outstanding", "status"]
    return rows[1:]


def test_bills_csv_takes_supplier_credits_off(books, monkeypatch):
    eng, owner = books
    bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _approve(eng, owner, "record_supplier_credit", {
        "bill": bill, "lines": [{"item": ITEM, "quantity": "2"}],
        "date": "2026-11-10"})
    early = _export_rows(eng, owner, {"areas": ["bills"], "to_date": "2026-11-07"})
    assert [(r[0], r[6], r[7]) for r in early] == [(bill, "1000.00", "submitted")]
    now = _export_rows(eng, owner, {"areas": ["bills"]})
    assert [(r[0], r[6], r[7]) for r in now] == [(bill, "800.00", "submitted")]


def test_bills_csv_with_a_full_credit_shows_zero_owed(books, monkeypatch):
    eng, owner = books
    bill = _order_and_bill(eng, owner)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    _approve(eng, owner, "record_supplier_credit", {
        "bill": bill, "lines": [{"item": ITEM, "quantity": "10"}],
        "date": "2026-11-10"})
    rows = _export_rows(eng, owner, {"areas": ["bills"]})
    assert [(r[0], r[6], r[7]) for r in rows] == [(bill, "0.00", "submitted")]
