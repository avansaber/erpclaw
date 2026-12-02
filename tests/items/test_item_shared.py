"""The item helpers other readers call: the text match, the code check and the add plans."""
from decimal import Decimal

import pytest

from erpclaw_core.codes import SERIES, ensure_unique_code
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.item_contracts import AddItem, _item_plan, _item_stock_plan, item_plan, item_stock_plan
from erpclaw_core.masters import create_item, filter_matches, master_page


def test_filter_matches_code_or_name():
    assert filter_matches("blt-m8", name="Bolt M8x30", code="BLT-M8-030")
    assert filter_matches("BLT-M8-030", name="Another Name", code="BLT-M8-030")
    assert filter_matches("red bolt", name="Red Bolt", code="R-1")
    assert filter_matches("bolt", name="Bolt M8x30", code="BLT-M8-030")
    assert filter_matches("bolt", name="Bolt M8x30")
    assert not filter_matches("zzz", name="Bolt M8x30", code="BLT-M8-030")
    assert not filter_matches("", name="Bolt M8x30", code="BLT-M8-030")


def test_core_series_are_item_and_supplier():
    assert SERIES == ("ITEM", "SUP")


def test_unique_code_check_refuses_a_taken_code():
    ensure_unique_code("W-9", lambda c: False, "W-9 is already an item code.")
    with pytest.raises(Refusal) as exc:
        ensure_unique_code("W-1", lambda c: True, "W-1 is already a supplier code.")
    assert exc.value.code == "code_exists"
    assert exc.value.message == "W-1 is already a supplier code."


def test_base_plan_runs_for_a_named_caller(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        inp = AddItem(name="New Gadget", price="5.00")
        assert item_plan(ctx, inp, caller="core") == item_plan(ctx, inp, caller="move_in")
        assert item_stock_plan(ctx, inp, caller="core") is None
        assert item_stock_plan(ctx, inp, caller="move_in") is None
        assert _item_plan(ctx, inp) == item_plan(ctx, inp, caller="core")
        assert _item_stock_plan(ctx, inp) is None


def test_base_plan_refuses_a_duplicate_name(engine):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as exc:
            item_plan(ctx, AddItem(name="Copper Wire", price="1.00"), caller="core")
    assert exc.value.code == "item_exists"


def test_master_page_matches_by_name_filter(engine):
    with engine.begin() as conn:
        create_item(company_ctx(conn), "Fernway Widget", Decimal("2.00"))
    with engine.connect() as conn:
        count, rows = master_page(company_ctx(conn), "item", 0, 25, name_filter="Fernway")
    assert count == 1
    assert [r["name"] for r in rows] == ["Fernway Widget"]


def test_master_page_query_falls_back_to_name(engine):
    with engine.begin() as conn:
        create_item(company_ctx(conn), "Fernway Widget", Decimal("2.00"))
    with engine.connect() as conn:
        count, rows = master_page(company_ctx(conn), "item", 0, 25, query="fernway")
    assert count == 1
    assert [r["name"] for r in rows] == ["Fernway Widget"]
