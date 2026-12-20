"""The count-plan tool's shape: schema, input checks, declarations, and records.

No books: every check here runs without the stock tables or the hub.
"""
import importlib.util
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from erpclaw_core.declarations import AreaDecl, DocumentDecl, ToolPlace
from erpclaw_stock import count_plans as plans
from erpclaw_stock import count_sheet_document as sheet

HERE = Path(__file__).resolve().parent


def test_tool_schema_names_warehouse_and_date():
    schema = plans.CONTRACT.tool_schema()
    assert schema["type"] == "function"
    function = schema["function"]
    assert function["name"] == "plan_stock_count"
    assert function["description"]
    parameters = function["parameters"]
    assert set(parameters["properties"]) == {"warehouse", "date"}
    assert parameters["required"] == ["warehouse"]
    assert parameters["properties"]["warehouse"]["minLength"] == 1
    assert parameters["properties"]["warehouse"]["maxLength"] == 140
    assert parameters["properties"]["warehouse"]["description"]
    assert parameters["properties"]["date"]["description"]


def test_contract_moves_no_money_and_posts_no_amount():
    assert plans.CONTRACT.effect == "write"
    assert plans.CONTRACT.plugin == "stock"
    assert plans.CONTRACT.moves_money is False
    assert plans.CONTRACT.amounts == ()
    assert plans.CONTRACT.planned is None


def test_inputs():
    good = plans.PlanStockCount.model_validate({"warehouse": "Main Warehouse"})
    assert good.warehouse == "Main Warehouse" and good.date is None
    dated = plans.PlanStockCount.model_validate({"warehouse": "Main Warehouse", "date": "2026-11-15"})
    assert dated.date.isoformat() == "2026-11-15"
    with pytest.raises(ValidationError):
        plans.PlanStockCount.model_validate({})
    with pytest.raises(ValidationError):
        plans.PlanStockCount.model_validate({"warehouse": "  "})
    with pytest.raises(ValidationError):
        plans.PlanStockCount.model_validate({"warehouse": "Main Warehouse", "date": "2026-13-45"})
    with pytest.raises(ValidationError):
        plans.PlanStockCount.model_validate({"warehouse": "Main Warehouse", "counted": "5"})


def test_plan_declares_its_series_and_place():
    assert plans.DECLARES["areas"] == [AreaDecl(
        key="stock_counts", words="stock counts: count plans, count sheets, stock value against the ledger",
        place=72)]
    assert plans.DECLARES["series"] == ["CP"]
    assert plans.DECLARES["tool_areas"] == {plans.NAME: ToolPlace(area="stock_counts", place=20)}
    assert [c.name for c in plans.CONTRACTS] == ["plan_stock_count"]
    assert plans.SERVICES == []


def test_sheet_declares_its_document():
    assert sheet.KIND == "count_sheet" and sheet.SERIES == "CP" and sheet.MODEL == "count_sheet_model"
    assert sheet.CountSheetIn.model_validate({"number": "CP-2026-00001"}).number == "CP-2026-00001"
    with pytest.raises(ValidationError):
        sheet.CountSheetIn.model_validate({"number": "CP-2026-00001", "format": "pdf"})
    assert sheet.DECLARES == {"documents": [
        DocumentDecl(kind="count_sheet", series="CP", model="count_sheet_model")]}
    assert sheet.CONTRACTS == []


def test_sheet_columns_are_item_lot_bin_unit_books_counted():
    assert [(c["key"], c["title"]) for c in sheet.COLUMNS] == [
        ("item", "Item"), ("lot", "Lot"), ("bin", "Bin"), ("unit", "Unit"), ("books", "Books"),
        ("counted", "Counted")]


def test_quantity_figure_falls_back_to_plain_text():
    class _Plain:
        pass

    assert plans._shown_quantity(_Plain(), Decimal("40")) == "40"

    recorded = []

    class _Rich:
        def quantity(self, value):
            recorded.append(value)
            return f"[{value}]"

    assert plans._shown_quantity(_Rich(), Decimal("40")) == "[40]"
    assert recorded == [Decimal("40")]


def _scenarios():
    spec = importlib.util.spec_from_file_location("count_plan_scenarios", HERE / "scenarios.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scenarios_offer_the_write_as_no_money():
    module = _scenarios()
    assert set(module.NO_MONEY_SCENARIOS) == {"plan_stock_count"}
    assert getattr(module, "MONEY_SCENARIOS", {}) == {}

