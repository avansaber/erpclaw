"""The reads name the buying and the selling unit of an item, and a short unit name lands among the item's own."""
from __future__ import annotations

import pytest

from erpclaw_core import approvals, masters
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import check_answer
from erpclaw_core.item_contracts import LIST_ITEMS, ListItems, list_items
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.units import stock_quantity
from erpclaw_stock import catalog
from stock_view_helpers import company, make_item, make_supplier, make_warehouse, read_list_stock, receive

DAY = "2026-10-20"


def _card(engine, cid, action, fields):
    card = approvals.propose(engine, REGISTRY.contracts[action], fields, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text


@pytest.fixture
def cid(engine):
    cid = company(engine)
    make_warehouse(engine, cid, "Main Warehouse", default=True)
    make_supplier(engine, cid, "Elm Bearing Foundry")
    make_item(engine, cid, "Pickle Jar", rate="2.75", unit="each", method="fifo")
    make_item(engine, cid, "Maple Tin", rate="5.50", unit="each", method="fifo")
    make_item(engine, cid, "Gadget", rate="9.00", unit="each", method="fifo")
    for size in (8, 14, 30, 36):
        _card(engine, cid, "add_unit", {"name": f"carton {size}", "category": "each", "factor": str(size)})
    _card(engine, cid, "set_item_units", {"item": "Pickle Jar", "purchase_unit": "carton 14"})
    _card(engine, cid, "set_item_units", {"item": "Maple Tin", "purchase_unit": "carton 8",
                                          "sales_unit": "carton 30"})
    receive(engine, cid, "Elm Bearing Foundry",
            [{"item": "Pickle Jar", "quantity": "120", "rate": "2.00"},
             {"item": "Maple Tin", "quantity": "100", "rate": "3.00"},
             {"item": "Gadget", "quantity": "5", "rate": "7.00"}], DAY, warehouse="Main Warehouse")
    return cid


def test_the_stock_list_names_the_other_units(engine, cid):
    out = read_list_stock(engine, cid)
    rows = out.text.splitlines()
    assert rows[0].startswith("Gadget @ Main Warehouse: 5 each on hand")
    assert rows[1].startswith("Maple Tin (carton 8 = 8 each) (carton 30 = 30 each) @ Main Warehouse: ")
    assert rows[2].startswith("Pickle Jar (carton 14 = 14 each) @ Main Warehouse: 120 each on hand")


def test_the_catalog_names_the_other_units(engine, cid):
    with engine.connect() as conn:
        out = catalog.run_list_catalog(company_ctx(conn, company_id=cid), catalog.ListCatalog())
    check_answer(catalog.LIST_CATALOG, out)  # the amounts stand in the order of the text
    rows = out.text.splitlines()
    assert "Pickle Jar: 2.75 USD per each (carton 14 = 14 each); 120 on hand" in rows
    assert "Maple Tin: 5.50 USD per each (carton 8 = 8 each) (carton 30 = 30 each); 100 on hand" in rows
    assert "Gadget: 9.00 USD per each; 5 on hand" in rows


def test_the_item_list_names_the_other_units(engine, cid):
    with engine.connect() as conn:
        out = list_items(company_ctx(conn, company_id=cid), ListItems())
    check_answer(LIST_ITEMS, out)
    rows = out.text.splitlines()
    assert "Pickle Jar: 2.75 USD per each (carton 14 = 14 each)" in rows
    assert "Maple Tin: 5.50 USD per each (carton 8 = 8 each) (carton 30 = 30 each)" in rows
    assert "Gadget: 9.00 USD per each" in rows


def test_a_short_unit_name_lands_among_the_units_of_the_item(engine, cid):
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        jar = masters.find_item(ctx, "Pickle Jar")
        tin = masters.find_item(ctx, "Maple Tin")
        gadget = masters.find_item(ctx, "Gadget")
        # one carton unit of the item: it lands, four carton units in the books or not
        assert stock_quantity(ctx, jar, 2, "carton").stock_quantity == 28
        # a carton for buying and another for selling: the question names these two only
        with pytest.raises(Refusal) as two:
            stock_quantity(ctx, tin, 2, "carton")
        assert two.value.code == "unit_ambiguous"
        assert sorted(two.value.options) == ["carton 30", "carton 8"]
        # an item with no other unit asks as before, among all of them
        with pytest.raises(Refusal) as four:
            stock_quantity(ctx, gadget, 2, "carton")
        assert sorted(four.value.options) == ["carton 14", "carton 30", "carton 36", "carton 8"]
        # the full name of any unit still works
        assert stock_quantity(ctx, gadget, 2, "carton 36").stock_quantity == 72


def test_the_full_name_of_a_unit_wins_over_a_longer_unit_of_the_item(engine, cid):
    _card(engine, cid, "add_unit", {"name": "carton", "category": "each", "factor": "5"})
    _card(engine, cid, "set_item_units", {"item": "Pickle Jar", "sales_unit": "carton 14"})
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_id=cid)
        jar = masters.find_item(ctx, "Pickle Jar")
        assert stock_quantity(ctx, jar, 2, "carton").stock_quantity == 10
        assert stock_quantity(ctx, jar, 2, "Carton").stock_quantity == 10
        assert stock_quantity(ctx, jar, 2, "carton 14").stock_quantity == 28
