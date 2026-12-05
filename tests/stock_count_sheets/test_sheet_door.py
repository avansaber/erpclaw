"""The sheet card through the door and the tool server.

It uses the registry entry for this write and the plan write.
"""
import pytest

from erpclaw_core import door


@pytest.fixture
def live(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_core.common import company_ctx
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        item = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == ctx.company_id,
            m.item.c.name == "Copper Wire")).scalar_one()
        stock.make_stock_item(ctx, item, "moving_average")
    owner = door.person(engine, "owner")
    card = door.act(engine, "record_opening_stock", {"lines": [
        {"item": "Copper Wire", "warehouse": "Main Warehouse",
         "quantity": "60", "rate": "18.00"}]}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "plan_stock_count", {"warehouse": "Main Warehouse"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return engine, owner, posted["data"]["number"]


def test_card_through_door(live):
    engine, owner, number = live
    card = door.act(engine, "record_count_sheet",
                    {"plan": number, "lines": [
                        {"item": "Copper Wire", "quantity": "59"}]}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Record a count sheet"
    assert any(row["label"] == "Copper Wire" for row in card["rows"])
    assert any(row["label"] == "Total adjustment" for row in card["rows"])
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["plan"] == number


def test_tool_call_lists_sheet(engine):
    owner = door.person(engine, "owner")
    tools = door.tools(engine, owner)
    names = [entry["function"]["name"] for entry in tools]
    assert "record_count_sheet" in names
