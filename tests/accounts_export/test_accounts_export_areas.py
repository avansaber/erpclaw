"""The areas filter: one area, all areas, and an unknown area."""
from __future__ import annotations

import zipfile

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, dialect, door, setup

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


def _one_invoice(eng, owner):
    _post(eng, owner, "add_customer", {"name": "Northwind Traders"})
    _post(eng, owner, "add_item", {"name": "Copper Wire", "price": "20.00"})
    _post(eng, owner, "create_invoice", {"customer": "Northwind Traders", "items": [
        {"item": "Copper Wire", "quantity": "10"}]})


def test_areas_journal_writes_journal_only(books):
    eng, owner = books
    _one_invoice(eng, owner)
    read = door.act(eng, "export_books", {"areas": ["journal"]}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["files"] == [{"name": "journal.csv", "rows": 2}]
    assert read["data"]["total_rows"] == 2
    assert read["text"].startswith("Wrote 1 file, 2 rows, to ")
    assert read["text"].endswith(
        str(db.data_root() / "exports" / read["data"]["path"]) + "." if dialect.is_sqlite(eng) else
        f"{read['data']['path']}. Download it from the exports page of the books server: "
        f"/exports/{read['data']['path']}")
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        assert zf.namelist() == ["journal.csv"]


def test_areas_empty_means_all(books):
    eng, owner = books
    _one_invoice(eng, owner)
    read = door.act(eng, "export_books", {"areas": []}, owner)
    assert read["kind"] == "read", read
    assert [entry["name"] for entry in read["data"]["files"]] == [
        "chart.csv", "journal.csv", "customers.csv", "suppliers.csv", "items.csv", "invoices.csv",
        "invoice_lines.csv", "payments.csv", "allocations.csv", "bills.csv", "stock.csv"]


def test_unknown_area_refuses(books):
    eng, owner = books
    read = door.act(eng, "export_books", {"areas": ["journal", "nope"]}, owner)
    assert read["kind"] == "refusal", read
    assert read["code"] == "area_unknown"
    assert read["text"] == "ERPClaw has no export area called nope."
