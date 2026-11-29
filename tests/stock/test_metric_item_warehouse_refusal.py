"""get_metric refuses item and warehouse for every figure other than stock_on_hand.

A filter the figure ignores reads as a filtered figure ("sales from the Main
warehouse" gave all warehouses' sales), so sales with warehouse or item is
refused, naming the figure that takes the filter; stock_on_hand with both
still works; the offered warehouse text says it is for the stock_on_hand
figure. An unknown measure keeps its own answer.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_stock import service as stock


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def _warehouse(engine, cid, name) -> None:
    with engine.begin() as conn:
        stock.create_warehouse(company_ctx(conn, company_id=cid), name, None, default=True)


def _item(engine, cid, name) -> None:
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=cid)
        iid = new_id()
        conn.execute(m.item.insert().values(id=iid, company_id=cid, name=name,
                                            unit="unit", standard_rate="15.00"))
        stock.make_stock_item(ctx, iid, "moving_average", None)


def _supplier(engine, cid, name) -> None:
    with engine.begin() as conn:
        conn.execute(m.party.insert().values(id=new_id(), company_id=cid, kind="supplier",
                                             name=name))


def _receive(engine, cid):
    card = approvals.propose(engine, REGISTRY.contracts["record_goods_received"],
                             {"supplier": "Acme Supplies",
                              "lines": [{"item": "Widget", "quantity": "100", "rate": "10.00"}],
                              "date": "2026-09-01", "warehouse": "Main Warehouse",
                              "settlement": "still_owed"}, company_id=cid)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text


def test_sales_with_warehouse_is_refused_and_names_stock_on_hand(engine):
    owner = door.person(engine)
    refused = door.act(engine, "get_metric",
                       {"metric": "sales", "warehouse": "Main Warehouse"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "metric_filter_not_supported"
    assert refused["field"] == "warehouse"
    assert "stock_on_hand" in refused["text"]


def test_sales_with_item_is_refused(engine):
    owner = door.person(engine)
    refused = door.act(engine, "get_metric", {"metric": "sales", "item": "Widget"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "metric_filter_not_supported"
    assert refused["field"] == "item"
    assert "stock_on_hand" in refused["text"]


def test_another_figure_with_warehouse_is_refused(engine):
    owner = door.person(engine)
    refused = door.act(engine, "get_metric",
                       {"metric": "profit", "warehouse": "Main Warehouse"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "metric_filter_not_supported"
    assert "stock_on_hand" in refused["text"]


def test_unknown_measure_with_warehouse_keeps_its_own_answer(engine):
    owner = door.person(engine)
    read = door.act(engine, "get_metric",
                    {"metric": "other", "warehouse": "Main Warehouse"}, owner)
    assert read["kind"] == "read", read
    assert "doesn't track that measure" in read["text"]


def test_stock_on_hand_with_item_and_warehouse_still_works(engine):
    cid, owner = _company(engine), door.person(engine)
    _warehouse(engine, cid, "Main Warehouse")
    _item(engine, cid, "Widget")
    _supplier(engine, cid, "Acme Supplies")
    _receive(engine, cid)
    read = door.act(engine, "get_metric",
                    {"metric": "stock_on_hand", "item": "Widget",
                     "warehouse": "Main Warehouse"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "1000.00"
    assert read["data"]["rows"] == [{"name": "Main Warehouse", "value": "1000.00"}]


def test_warehouse_text_says_for_the_stock_on_hand_figure():
    load_plugins()
    schema = REGISTRY.contracts["get_metric"].tool_schema()["function"]
    assert "for the stock_on_hand figure" in schema["parameters"]["properties"]["warehouse"]["description"]
