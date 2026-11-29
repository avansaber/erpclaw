"""record_opening_position says that it also takes old customer debts and stock.

The description said only bank, cash and supplier, and customer_lines,
stock_lines and their fields had no descriptions, so a model reading only
descriptions found no tool for old customer debts or stock. The empty_opening
refusal repeated only bank, cash and supplier.
"""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY, load_plugins


def _schema():
    """The tool entry the model sees for record_opening_position."""
    load_plugins()
    return REGISTRY.contracts["record_opening_position"].tool_schema()


def test_description_names_bank_cash_supplier_customer_stock_and_equity():
    desc = _schema()["function"]["description"].lower()
    for word in ("bank", "cash", "supplier", "customer", "stock", "equity"):
        assert word in desc, word


def test_each_list_and_field_has_a_description():
    params = _schema()["function"]["parameters"]
    for lst in ("bank_lines", "supplier_lines", "customer_lines", "stock_lines"):
        assert params["properties"][lst].get("description"), lst
        fields = params["properties"][lst]["items"]["properties"]
        for name, node in sorted(fields.items()):
            assert node.get("description"), f"{lst}.{name}"


def test_empty_opening_names_all_four(engine):
    owner = door.person(engine)
    out = door.act(engine, "record_opening_position", {}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "empty_opening", out
    text = out["text"].lower()
    for word in ("bank", "supplier", "customer", "stock"):
        assert word in text, word
