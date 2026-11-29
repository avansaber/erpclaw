"""bills.csv maps the purchases bill table: a submitted bill and a draft."""
from __future__ import annotations

import csv
import io
import zipfile

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"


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


def test_bills_csv_maps_two_bills(books):
    eng, owner = books
    _post(eng, owner, "add_supplier", {"name": "City Power"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Electricity", "amount": "250.00"}],
                                      "date": "2026-11-10", "due_date": "2026-12-10"})
    _post(eng, owner, "record_bill", {"supplier": "City Power",
                                      "lines": [{"account": "Phone", "amount": "100.00"}],
                                      "date": "2026-11-12", "due_date": "2026-12-12", "submit": False})
    read = door.act(eng, "export_books", {"areas": ["bills"]}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["files"] == [{"name": "bills.csv", "rows": 2}]
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        body = zf.read("bills.csv").decode("utf-8")
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["number", "supplier", "bill_date", "due_date", "currency", "total", "outstanding", "status"]
    assert rows[1:] == [
        ["BILL-2026-00001", "City Power", "2026-11-10", "2026-12-10", "USD", "250.00", "250.00", "submitted"],
        ["BILL-2026-00002", "City Power", "2026-11-12", "2026-12-12", "USD", "100.00", "0.00", "draft"]]
