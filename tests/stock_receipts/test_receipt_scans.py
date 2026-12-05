"""Receipts by barcode: the scan gives the item and its unit, an unknown scan and a
scan that disagrees with the line are refused."""
from __future__ import annotations

import pytest

import receipt_books as books


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _ready(eng, owner):
    books.add_stock_item(eng, owner, "Widget", price="12.00", method="fifo")
    books.add_stock_item(eng, owner, "Gizmo", price="40.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.add_barcode_row(eng, "5901234123457", "EAN-13", "Widget")


def test_model_sees_the_scan_field():
    assert "scan" in books.offered_line_schema()["properties"]


def test_receipt_by_scan_only(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"scan": "5901234123457", "quantity": "50", "rate": "12.00"}]})
    assert books.filled_map(card) == {"date": books.TODAY}
    found = books.rows(card)
    assert found["Widget"]["amounts"] == ["12.00", "600.00"]
    assert found["Total"]["amounts"] == ["600.00"]
    assert posted["data"]["number"] == "GR-2026-00001"


def test_unknown_scan_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"scan": "123", "quantity": "1", "rate": "12.00"}]})
    assert out["code"] == "scan_unknown", out
    assert out["field"] == "lines.0.scan", out


def test_scan_beside_another_item_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"item": "Gizmo", "scan": "5901234123457", "quantity": "1", "rate": "40.00"}]})
    assert out["code"] == "scan_mismatch", out
    assert out["field"] == "lines.0.scan", out


def test_box_barcode_gives_the_unit(made):
    eng, owner = made
    _ready(eng, owner)
    books.add_stock_item(eng, owner, "Nail", price="0.03", method="fifo")
    books.add_unit_row(eng, "each", "each", "1")
    books.add_unit_row(eng, "box", "each", "1000")
    books.add_barcode_row(eng, "BOX-1", "plain", "Nail", unit="box")
    card, posted = books.play(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"scan": "BOX-1", "quantity": "10", "rate": "30.00"}]})
    found = books.rows(card)
    assert found["Nail"]["amounts"] == ["30.00", "300.00"]
    assert found["Nail"]["value"] == ("10 box (10,000 each) at 30.00 USD per box; "
                                     "into Main Warehouse (0 on hand now): 300.00 USD")
    assert posted["data"]["number"] == "GR-2026-00001"


def test_scan_beside_another_unit_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    books.add_stock_item(eng, owner, "Nail", price="0.03", method="fifo")
    books.add_unit_row(eng, "each", "each", "1")
    books.add_unit_row(eng, "box", "each", "1000")
    books.add_barcode_row(eng, "BOX-1", "plain", "Nail", unit="box")
    out = books.refuse(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"scan": "BOX-1", "quantity": "10", "rate": "30.00", "unit": "each"}]})
    assert out["code"] == "scan_mismatch", out
    assert out["field"] == "lines.0.scan", out


def test_scan_through_the_server_tool(made):
    eng, owner = made
    _ready(eng, owner)
    posted = books.mcp_post(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"scan": "5901234123457", "quantity": "50", "rate": "12.00"}]}, "s-receipt-scan")
    assert posted["data"]["number"] == "GR-2026-00001"
