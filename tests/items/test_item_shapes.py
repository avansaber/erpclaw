"""Tool shapes a model sees for the item record."""
import pytest

from erpclaw_core.plugins import REGISTRY


def _schema(name):
    return REGISTRY.contracts[name].tool_schema()["function"]["parameters"]


def test_add_change_and_list_shapes_hold_new_fields():
    add = _schema("add_item")["properties"]
    assert set(add) >= {"name", "price", "unit", "kind", "valuation_method", "warehouse",
                        "inventory_account", "new_item", "code", "status", "lot_tracked",
                        "lot_required_on", "serial_tracked", "shelf_life_days", "min_shelf_life_days"}
    assert add["code"]["description"] == \
        "Item code, e.g. BLT-M8-030. AUTO for the next code. Leave out for none."
    assert add["status"]["description"] == \
        "active, blocked_buy, blocked_sale, blocked_all or discontinued. Leave out for active."
    assert add["lot_tracked"]["description"] == "True to track lots of these goods."
    assert add["lot_required_on"]["description"] == "receipt, issue, both or none: where a lot number is required."
    assert add["serial_tracked"]["description"] == "True to track a serial number for each unit."
    assert add["shelf_life_days"]["description"] == "Days from receipt to expiry."
    assert add["min_shelf_life_days"]["description"] == "Fewest days of shelf life a receipt should have."
    change = _schema("change_item")["properties"]
    assert set(change) >= {"item", "name", "new_item", "code", "status", "lot_tracked",
                           "lot_required_on", "serial_tracked", "shelf_life_days",
                           "min_shelf_life_days", "replaced_by"}
    assert change["name"]["description"] == "The new name, if changed."
    assert change["replaced_by"]["description"] == "The item that replaces this one. Sets discontinued."
    assert "required" not in _schema("change_item") or "item" in _schema("change_item").get("required", ["item"])
    listed = _schema("list_items")["properties"]
    assert set(listed) >= {"name_filter", "page", "query"}
    assert listed["query"]["description"] == "Code or name to find."
    assert not _schema("list_items").get("required")
    assert add["name"]["description"] == "The item's name exactly as the owner said it."
    for tool, props in (("add_item", add), ("change_item", change)):
        for field_name, spec in props.items():
            if tool == "add_item" and field_name in ("name", "unit", "kind"):
                continue
            assert "owner" not in spec.get("description", "").lower(), (field_name, spec)
    assert "owner" not in listed["query"].get("description", "").lower()


def test_shelf_fields_are_integers_not_numbers():
    add = _schema("add_item")["properties"]
    assert add["shelf_life_days"]["type"] == "integer"
    assert add["min_shelf_life_days"]["type"] == "integer"
    change = _schema("change_item")["properties"]
    assert change["shelf_life_days"]["type"] == "integer"
    assert change["min_shelf_life_days"]["type"] == "integer"


def test_customers_and_suppliers_keep_plain_list_input():
    customers = _schema("list_customers")["properties"]
    suppliers = _schema("list_suppliers")["properties"]
    assert "query" not in customers
    assert "query" not in suppliers
