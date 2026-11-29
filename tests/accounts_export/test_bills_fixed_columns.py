"""bills.csv has fixed columns, with the currency always present.

The header is the same eight columns with and without a foreign bill in the
range, and with no bills at all.
"""
from __future__ import annotations

import csv
import io
import zipfile

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
HEADER = ["number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status"]


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Export Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _bills_csv(eng, owner, **fields):
    read = door.act(eng, "export_books", {"areas": ["bills"], **fields}, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        body = zf.read("bills.csv").decode("utf-8")
    return list(csv.reader(io.StringIO(body)))


def test_home_only_bills_keep_the_currency_column(books):
    eng, owner = books
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Electricity", "amount": "250.00"}],
                                      "date": "2026-11-10", "due_date": "2026-12-10"})
    rows = _bills_csv(eng, owner)
    assert rows[0] == HEADER
    assert rows[1:] == [
        ["BILL-2026-00001", "City Power", "2026-11-10", "2026-12-10", "USD", "250.00",
         "250.00", "submitted"]]


def test_same_columns_with_and_without_a_foreign_bill(books):
    eng, owner = books
    _post(eng, owner, "add_supplier", {"name": "Berlin Supplier"})
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "record_bill", {"supplier": "Berlin Supplier",
                                      "lines": [{"account": "Electricity", "amount": "800.00"}],
                                      "date": "2026-11-05", "due_date": "2026-12-05",
                                      "currency": "EUR", "rate": "1.085"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Electricity", "amount": "250.00"}],
                                      "date": "2026-11-10", "due_date": "2026-12-10"})
    mixed = _bills_csv(eng, owner)
    assert mixed[0] == HEADER
    assert mixed[1:] == [
        ["BILL-2026-00001", "Berlin Supplier", "2026-11-05", "2026-12-05", "EUR", "800.00",
         "800.00", "submitted"],
        ["BILL-2026-00002", "City Power", "2026-11-10", "2026-12-10", "USD", "250.00",
         "250.00", "submitted"]]
    home_only = _bills_csv(eng, owner, from_date="2026-11-10", to_date="2026-11-10")
    assert home_only[0] == HEADER
    assert home_only[0] == mixed[0]
    assert home_only[1:] == [
        ["BILL-2026-00002", "City Power", "2026-11-10", "2026-12-10", "USD", "250.00",
         "250.00", "submitted"]]


def test_empty_range_keeps_the_currency_column(books):
    eng, owner = books
    rows = _bills_csv(eng, owner)
    assert rows == [HEADER]
