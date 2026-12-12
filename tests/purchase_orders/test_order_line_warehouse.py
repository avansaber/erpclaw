"""Each stock line of a purchase order names the warehouse its goods go to: the one said on
the line, else the item's own warehouse, and the card shows it without filling anything in."""
from __future__ import annotations

import pytest

pytest.importorskip("erpclaw_purchases.order_tables", reason="needs the purchase order tables")

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import order_changes as changes
from erpclaw_stock import service as stock

from order_helpers import (ACCOUNT, DELIVERY, SUPPLIER, add_item, add_supplier, commit, context, preview,
                           stored_lines, stored_order)

MAIN = "Main Warehouse"
EAST = "East Store"


def _books(engine):
    """Books with Main Warehouse as the company default beside East Store, Widget with no own
    default and Bolt whose own default is East Store."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        main = stock.create_warehouse(ctx, MAIN, default=True)
        east = stock.create_warehouse(ctx, EAST)
        widget = add_item(ctx, "Widget", "20.00")
        stock.make_stock_item(ctx, widget["id"], "moving_average")
        bolt = add_item(ctx, "Bolt", "5.00")
        stock.make_stock_item(ctx, bolt["id"], "moving_average", east)
        freight = add_item(ctx, "Freight", "50.00")
        return ctx.company_id, {"main": main, "east": east, "freight": freight["id"]}


def _args(lines):
    return {"supplier": SUPPLIER, "delivery_date": DELIVERY, "lines": lines}


def _warehouse_pairs(card):
    return [p for p in card.filled_in if p["field"].endswith(".warehouse")]


def test_an_unnamed_warehouse_is_the_item_default(engine):
    _, ids = _books(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        shown = preview(ctx, _args([{"item": "Widget", "quantity": "10", "rate": "20.00"}]))
        card = shown.card
        assert {label: value for label, value in card.lines}["Warehouse"] == MAIN
        assert _warehouse_pairs(card) == []
        out = commit(ctx, _args([{"item": "Widget", "quantity": "10", "rate": "20.00"}]), "order-line-main")
        [line] = stored_lines(ctx, stored_order(ctx, out.data["number"])["id"])
        assert line["warehouse_id"] == ids["main"]


def test_an_unnamed_warehouse_prefers_the_items_own_default(engine):
    _, ids = _books(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        shown = preview(ctx, _args([{"item": "Bolt", "quantity": "10", "rate": "5.00"}]))
        card = shown.card
        assert {label: value for label, value in card.lines}["Warehouse"] == EAST
        assert _warehouse_pairs(card) == []
        out = commit(ctx, _args([{"item": "Bolt", "quantity": "10", "rate": "5.00"}]), "order-line-bolt")
        [line] = stored_lines(ctx, stored_order(ctx, out.data["number"])["id"])
        assert line["warehouse_id"] == ids["east"]


def test_a_named_warehouse_is_stored(engine):
    _, ids = _books(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        shown = preview(ctx, _args([{"item": "Widget", "quantity": "10", "rate": "20.00",
                                     "warehouse": EAST}]))
        assert _warehouse_pairs(shown.card) == []
        out = commit(ctx, _args([{"item": "Widget", "quantity": "10", "rate": "20.00",
                                  "warehouse": EAST}]), "order-line-east")
        [line] = stored_lines(ctx, stored_order(ctx, out.data["number"])["id"])
        assert line["warehouse_id"] == ids["east"]


def test_an_unknown_warehouse_is_refused(engine):
    _books(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args([{"item": "Widget", "quantity": "10", "rate": "20.00",
                                 "warehouse": "Back Room"}]))
    assert caught.value.code == "warehouse_unknown"
    assert caught.value.data["field"] == "lines.0.warehouse"
    assert [c["label"] for c in caught.value.data["choices"]] == [MAIN, EAST]


def test_a_service_line_names_no_warehouse(engine):
    _books(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args([{"item": "Freight", "quantity": "1", "rate": "50.00",
                                 "account": ACCOUNT, "warehouse": MAIN}]))
        assert caught.value.code == "warehouse_on_service_line"
        assert caught.value.data["field"] == "lines.0.warehouse"
        assert caught.value.message == "Freight is a service item, so its line names no warehouse."
        shown = preview(ctx, _args([{"item": "Freight", "quantity": "1", "rate": "50.00",
                                     "account": ACCOUNT}]))
        assert "Warehouse" not in {label for label, _ in shown.card.lines}
        out = commit(ctx, _args([{"item": "Freight", "quantity": "1", "rate": "50.00",
                                  "account": ACCOUNT}]), "order-line-freight")
        [line] = stored_lines(ctx, stored_order(ctx, out.data["number"])["id"])
        assert line["warehouse_id"] is None


def test_added_lines_name_their_warehouse(engine):
    _, ids = _books(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        out = commit(ctx, _args([{"item": "Widget", "quantity": "10", "rate": "20.00"}]),
                     "order-line-change")
        number = out.data["number"]
        inp = changes.ChangePurchaseOrder.model_validate({
            "order": number,
            "add_lines": [{"item": "Widget", "quantity": "10", "rate": "20.00", "warehouse": EAST}]})
        shown = changes.preview_change(ctx, inp)
        adds = [value for label, value in shown.card.lines if label == "Add"]
        assert len(adds) == 1
        assert adds[0].endswith("; warehouse East Store")
        assert [p for p in shown.card.filled_in if p["field"].endswith(".warehouse")] == []
        changes.commit_change(ctx, inp, "order-line-change-add")
        lines = stored_lines(ctx, stored_order(ctx, number)["id"])
        assert [line["warehouse_id"] for line in lines] == [ids["main"], ids["east"]]


def test_an_order_from_proposals_stores_the_levels_warehouse(engine):
    company_id, ids = _books(engine)
    card = approvals.propose(engine, REGISTRY.contracts["set_reorder_level"], {
        "item": "Widget", "warehouse": EAST, "level": "15", "quantity": "10", "supplier": SUPPLIER},
        company_id=company_id)
    assert card.status == "card", card
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    card = approvals.propose(engine, REGISTRY.contracts["order_from_proposals"],
                             {"delivery_date": DELIVERY}, company_id=company_id)
    assert card.status == "card", card
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    with engine.connect() as conn:
        [line] = stored_lines(context(conn), stored_order(context(conn), out.data["numbers"][0])["id"])
        assert line["warehouse_id"] == ids["east"]
