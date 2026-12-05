"""The reorder level card: its rows, figures and filled-in warehouse, and every refusal."""
from __future__ import annotations

from reorder_books import figures, fresh, refused, set_level


def test_widget_card_with_supplier(engine):
    b = fresh(engine)
    card, out = set_level(b, item="Widget", warehouse="Main Warehouse", level="20", quantity="50",
                          supplier="Elm Bearing Foundry")
    assert card.status == "card", (card.status, card.text)
    shown = figures(card)
    assert (shown["Level"], shown["Quantity"], shown["Factor"]) == (["20"], ["50"], ["100"])
    assert {line[0]: line[1] for line in card.card["lines"]}["Supplier"] == "Elm Bearing Foundry"
    assert card.card["books"] == ["Nothing is posted."]
    assert card.card.get("filled_in", []) == []
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"item": "Widget", "warehouse": "Main Warehouse"}


def test_unnamed_warehouse_fills_the_default(engine):
    b = fresh(engine)
    card, out = set_level(b, item="Gizmo", level="100", quantity="20")
    assert card.status == "card", (card.status, card.text)
    assert figures(card)["Level"] == ["100"]
    assert figures(card)["Quantity"] == ["20"]
    assert card.card["filled_in"] == [
        {"field": "warehouse", "value": "Main Warehouse", "why": "default",
         "text": "Main Warehouse: you did not name a warehouse, so the default warehouse is used."}]
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"item": "Gizmo", "warehouse": "Main Warehouse"}


def test_maximum_multiple_and_window_rows(engine):
    b = fresh(engine)
    card, _ = set_level(b, item="Gizmo", level="30", quantity="10", maximum="100", multiple="25",
                        demand_period=30, demand_factor="100")
    assert card.status == "card", (card.status, card.text)
    shown = figures(card)
    assert (shown["Level"], shown["Quantity"], shown["Maximum"], shown["Multiple"],
            shown["Demand window"], shown["Factor"]) == (
            ["30"], ["10"], ["100"], ["25"], ["30"], ["100"])
    assert {line[0]: line[1] for line in card.card["lines"]}["Demand window"] == "30 days"
    assert {line[0]: line[1] for line in card.card["lines"]}["Factor"] == "100%"


def test_unknown_item_is_refused(engine):
    b = fresh(engine)
    assert refused(b, "set_reorder_level",
                   {"item": "Sprocket", "level": "20", "quantity": "50"}).code == "item_unknown"


def test_service_item_is_refused(engine):
    b = fresh(engine)
    b.run("add_item", name="Consulting", price="100.00")
    hit = refused(b, "set_reorder_level", {"item": "Consulting", "level": "20", "quantity": "50"})
    assert hit.code == "item_not_stock"
    assert "service item" in str(hit)


def test_unknown_warehouse_is_refused(engine):
    b = fresh(engine)
    hit = refused(b, "set_reorder_level",
                  {"item": "Widget", "warehouse": "Leeds", "level": "20", "quantity": "50"})
    assert hit.code == "warehouse_unknown"
    assert hit.options == ["Main Warehouse"]


def test_bad_amounts_are_refused(engine):
    b = fresh(engine)
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "many", "quantity": "50"}).code == "bad_amount"
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "-20", "quantity": "50"}).code == "bad_amount"
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "20", "quantity": "50", "multiple": "0"}).code == "bad_amount"
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "20", "quantity": "50",
                    "demand_factor": "0"}).code == "bad_amount"


def test_zero_quantity_asks_for_a_quantity(engine):
    b = fresh(engine)
    hit = refused(b, "set_reorder_level", {"item": "Widget", "level": "20", "quantity": "0"})
    assert hit.code == "reorder_no_quantity"
    assert str(hit) == "Please set a reorder quantity."


def test_maximum_under_level_is_refused(engine):
    b = fresh(engine)
    hit = refused(b, "set_reorder_level",
                  {"item": "Widget", "level": "30", "quantity": "10", "maximum": "20"})
    assert hit.code == "reorder_max_under_min"


def test_bad_periods_are_refused(engine):
    b = fresh(engine)
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "20", "quantity": "50",
                    "demand_period": 0}).code == "bad_period"
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "20", "quantity": "50",
                    "demand_period": 367}).code == "bad_period"
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "20", "quantity": "50",
                    "demand_period": "a month"}).code == "bad_period"


def test_second_level_for_the_pair_is_refused(engine):
    b = fresh(engine)
    set_level(b, item="Widget", warehouse="Main Warehouse", level="20", quantity="50")
    hit = refused(b, "set_reorder_level",
                  {"item": "Widget", "warehouse": "Main Warehouse", "level": "30", "quantity": "60"})
    assert hit.code == "reorder_duplicate"


def test_unknown_supplier_is_refused(engine):
    b = fresh(engine)
    assert refused(b, "set_reorder_level",
                   {"item": "Widget", "level": "20", "quantity": "50",
                    "supplier": "No Such Foundry"}).code == "supplier_unknown"
