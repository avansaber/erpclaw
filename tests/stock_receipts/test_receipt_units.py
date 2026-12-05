"""A receipt in another unit: the quantity and the rate are in that unit, code reads
the factor, and the money of the line never changes."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import receipt_books as books


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _ready(eng, owner):
    books.add_stock_item(eng, owner, "Nail", price="0.03", method="fifo")
    books.ensure_extended_schema(eng)
    books.add_unit_row(eng, "each", "each", "1")
    books.add_unit_row(eng, "box", "each", "1000")


def test_model_sees_the_unit_field():
    assert "unit" in books.offered_line_schema()["properties"]


def test_ten_boxes_at_thirty(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                           "warehouse": books.WAREHOUSE,
                                           "lines": [{"item": "Nail", "quantity": "10", "rate": "30.00",
                                                      "unit": "box"}]})
    assert books.filled_map(card) == {"date": books.TODAY}
    found = books.rows(card)
    assert found["Nail"]["amounts"] == ["30.00", "300.00"]
    assert found["Nail"]["value"] == ("10 box (10,000 each) at 30.00 USD per box; "
                                     "into Main Warehouse (0 on hand now): 300.00 USD")
    assert found["Total"]["amounts"] == ["300.00"]
    assert found["Total owed"]["amounts"] == ["300.00"]
    assert [part["amount"] for part in card["books"]] == ["300.00", "300.00"]
    assert posted["data"]["number"] == "GR-2026-00001"
    assert [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]] == [
        ("1300", "debit", "300.00"), ("2100", "credit", "300.00")]
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert len(heads) == 1
        assert str(heads[0]["qty"]) == "10000" and str(heads[0]["value"]) == "300.00"
    entries = books.entry_rows(eng)
    assert len(entries) == 1
    assert entries[0]["unit"] == "box" and str(entries[0]["unit_qty"]) == "10"
    assert str(entries[0]["qty"]) == "10000"


def test_unknown_unit_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "warehouse": books.WAREHOUSE,
                                    "lines": [{"item": "Nail", "quantity": "10", "rate": "30.00",
                                               "unit": "crate"}]})
    assert out["code"] == "unit_unknown", out
    assert out["field"] == "lines.0.unit", out
    assert "crate" in out["text"], out


def test_boxes_through_the_server_tool(made):
    eng, owner = made
    _ready(eng, owner)
    posted = books.mcp_post(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                         "warehouse": books.WAREHOUSE,
                                         "lines": [{"item": "Nail", "quantity": "10", "rate": "30.00",
                                                    "unit": "box"}]}, "s-receipt-boxes")
    assert posted["data"]["number"] == "GR-2026-00001"
