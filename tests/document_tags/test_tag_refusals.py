"""Tag refusals on invoice lines, bill lines and expenses, each with its field path:
an unknown kind, an unknown value, a frozen value and six tags."""
from __future__ import annotations

import pytest

from erpclaw_core import door

from helpers import approve, make_books


@pytest.fixture
def books(monkeypatch):
    yield from make_books(monkeypatch)

CUSTOMER = "Northwind Traders"
SUPPLIER = "City Power"


def _invoice_fields(dimensions):
    return {"customer": CUSTOMER,
            "items": [{"item": "Copper Wire", "quantity": "1", "dimensions": dimensions}]}


def _bill_fields(dimensions):
    return {"supplier": SUPPLIER,
            "lines": [{"account": "Electricity", "amount": "10.00", "dimensions": dimensions}]}


def _expense_fields(dimensions):
    return {"amount": "10.00", "account": "Electricity", "dimensions": dimensions}


CASES = [
    ("create_invoice", _invoice_fields, "items.0.dimensions"),
    ("record_bill", _bill_fields, "lines.0.dimensions"),
    ("record_expense", _expense_fields, "dimensions"),
]


@pytest.mark.parametrize("action,fields,path", CASES)
def test_unknown_kind_refuses_with_field(books, action, fields, path):
    eng, owner = books
    out = door.act(eng, action, fields({"No Such Kind": "North"}), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_kind_unknown"
    assert out["field"] == path


@pytest.mark.parametrize("action,fields,path", CASES)
def test_unknown_value_refuses_with_field(books, action, fields, path):
    eng, owner = books
    out = door.act(eng, action, fields({"Department": "No Such Value"}), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_unknown"
    assert out["field"] == path


@pytest.mark.parametrize("action,fields,path", CASES)
def test_frozen_value_refuses_with_field(books, action, fields, path):
    eng, owner = books
    approve(eng, owner, "freeze_dimension_value", {"kind": "Department", "value": "North"})
    out = door.act(eng, action, fields({"Department": "North"}), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "dimension_value_frozen"
    assert out["field"] == path


@pytest.mark.parametrize("action,fields,path", CASES)
def test_six_tags_refuse_with_field(books, action, fields, path):
    eng, owner = books
    for n in range(2, 7):
        approve(eng, owner, "add_dimension_kind", {"name": f"Kind{n}"})
        approve(eng, owner, "add_dimension_value", {"kind": f"Kind{n}", "name": "Any"})
    out = door.act(eng, action, fields(
        {"Department": "North", **{f"Kind{n}": "Any" for n in range(2, 7)}}), owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "too_many_dimensions"
    assert out["field"] == path
