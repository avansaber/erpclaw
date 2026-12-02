"""With sales switched off, the export still holds the invoices and payments areas.

The export holds every loaded plugin's files whether the plugin is on or off in the books.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, plugins, setup
from erpclaw_export.areas import AREAS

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


def test_export_holds_invoices_and_payments_with_sales_off(books):
    eng, owner = books
    _one_invoice(eng, owner)
    before = door.act(eng, "export_books", {"areas": ["invoices", "payments"]}, owner)
    assert before["kind"] == "read", before
    with eng.begin() as conn:
        plugins.disable_plugin(conn, "sales_documents")
        plugins.disable_plugin(conn, "year_end")
        plugins.disable_plugin(conn, "sales")
    assert "invoices" in list(AREAS) and "payments" in list(AREAS)
    after = door.act(eng, "export_books", {"areas": ["invoices", "payments"]}, owner)
    assert after["kind"] == "read", after
    assert after["data"]["files"] == before["data"]["files"]
    assert after["data"]["total_rows"] == before["data"]["total_rows"]
