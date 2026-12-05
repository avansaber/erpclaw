"""Receipts with serial numbers: one, a range, and every refusal of a serial line."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import receipt_books as books


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _ready(eng, owner):
    books.add_stock_item(eng, owner, "Pump", price="180.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.mark_item(eng, "Pump", serial_tracked=True)


def _receipt(item, quantity, rate, **more):
    line = {"item": item, "quantity": quantity, "rate": rate}
    line.update(more)
    return {"supplier": books.SUPPLIER, "settlement": "still_owed",
            "warehouse": books.WAREHOUSE, "lines": [line]}


def test_model_sees_the_serial_fields():
    seen = books.offered_line_schema()["properties"]
    assert "serial" in seen and "first_serial" in seen and "serial_count" in seen


def test_three_serials_from_a_range(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, _receipt(
        "Pump", "3", "180.00", first_serial="P-101", serial_count=3))
    assert books.filled_map(card) == {"date": books.TODAY}
    found = books.rows(card)
    assert found["Pump"]["amounts"] == ["180.00", "540.00"]
    assert found["Serials"]["value"] == "P-101 to P-103"
    assert found["Total"]["amounts"] == ["540.00"]
    assert posted["data"]["number"] == "GR-2026-00001"
    assert sorted(row["number"] for row in books.serial_rows(eng)) == ["P-101", "P-102", "P-103"]
    entries = books.entry_rows(eng)
    assert len(entries) == 3
    assert [str(row["qty"]) for row in entries] == ["1", "1", "1"]
    assert {row["line_no"] for row in entries} == {1}
    from decimal import Decimal
    assert sum((Decimal(str(row["value"])) for row in entries), Decimal(0)) == Decimal("540.00")
    assert len({row["serial_id"] for row in entries}) == 3
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert str(heads[0]["qty"]) == "3" and str(heads[0]["value"]) == "540.00"


def test_one_serial(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, _receipt("Pump", "1", "180.00", serial="S-9"))
    assert books.rows(card)["Serials"]["value"] == "S-9"
    assert posted["data"]["number"] == "GR-2026-00001"


def test_missing_serial_is_a_plain_receipt(made):
    eng, owner = made
    _ready(eng, owner)
    card, posted = books.play(eng, owner, _receipt("Pump", "1", "180.00"))
    assert "Serials" not in books.rows(card)
    assert posted["data"]["number"] == "GR-2026-00001"
    assert books.serial_rows(eng) == []
    entries = books.entry_rows(eng)
    assert [str(row["qty"]) for row in entries] == ["1"]
    assert {row["serial_id"] for row in entries} == {None}


def test_single_serial_with_two_units_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, _receipt("Pump", "2", "180.00", serial="S-9"))
    assert out["code"] == "serial_quantity", out
    assert out["field"] == "lines.0.serial", out
    assert "the quantity is 1, not 2" in out["text"], out


def test_count_beside_quantity_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, _receipt(
        "Pump", "3", "180.00", first_serial="P-101", serial_count=2))
    assert out["code"] == "serial_count_mismatch", out
    assert out["field"] == "lines.0.serial_count", out
    assert "2 serials from P-101 do not match the quantity 3" in out["text"], out


def test_range_without_digits_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, _receipt(
        "Pump", "2", "180.00", first_serial="PUMP", serial_count=2))
    assert out["code"] == "serial_range_bad", out
    assert out["field"] == "lines.0.first_serial", out


def test_same_serial_twice_on_one_receipt_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, {
        "supplier": books.SUPPLIER, "settlement": "still_owed", "warehouse": books.WAREHOUSE,
        "lines": [{"item": "Pump", "quantity": "1", "rate": "180.00", "serial": "S-9"},
                  {"item": "Pump", "quantity": "1", "rate": "180.00", "serial": "s-9"}]})
    assert out["code"] == "serial_stock_on_hand", out
    assert "is already on this receipt" in out["text"], out


def test_one_serial_and_a_range_together_are_refused(made):
    eng, owner = made
    _ready(eng, owner)
    out = books.refuse(eng, owner, _receipt(
        "Pump", "3", "180.00", serial="P-101", first_serial="P-101", serial_count=3))
    assert out["code"] == "serial_quantity", out
    assert out["field"] == "lines.0.serial", out
    assert "give either one serial or a first serial with its count, not both" in out["text"], out


@pytest.mark.parametrize("fields,field", [
    ({"first_serial": "P-101"}, "lines.0.serial_count"),
    ({"serial_count": 3}, "lines.0.first_serial"),
])
def test_half_a_range_names_the_missing_field(made, fields, field):
    eng, owner = made
    _ready(eng, owner)
    line = {"item": "Pump", "quantity": "3", "rate": "180.00"}
    line.update(fields)
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "warehouse": books.WAREHOUSE, "lines": [line]})
    assert out["code"] == "serial_count_mismatch", out
    assert out["field"] == field, out


def test_serial_on_hand_is_refused(made):
    eng, owner = made
    _ready(eng, owner)
    books.play(eng, owner, _receipt("Pump", "3", "180.00", first_serial="P-101", serial_count=3))
    out = books.refuse(eng, owner, _receipt("Pump", "1", "180.00", serial="P-102"))
    assert out["code"] == "serial_stock_on_hand", out
    assert "P-102" in out["text"] and "Main Warehouse" in out["text"], out


def test_serials_through_the_server_tool(made):
    eng, owner = made
    _ready(eng, owner)
    posted = books.mcp_post(eng, owner, _receipt(
        "Pump", "3", "180.00", first_serial="P-101", serial_count=3), "s-receipt-serials")
    assert posted["data"]["number"] == "GR-2026-00001"
