"""The receipt line's offered shape: the seven new fields, an item that is optional
beside a scan, and the line's field checks, each naming its line field."""
from __future__ import annotations

import pytest

from erpclaw_core import door

import receipt_books as books

LINE_DESCRIPTIONS = {
    "scan": "The barcode text scanned for this line.",
    "unit": "The unit the quantity and price are in, e.g. box. Leave out for the item's stock unit.",
    "lot": "The lot or batch number on the goods, only if the owner named one.",
    "expiry": "The lot's expiry date, if the owner said one.",
    "serial": "The serial number of a single unit.",
    "first_serial": "The first serial number of a range, e.g. P-101.",
    "serial_count": "How many serial numbers the range holds.",
}


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _numbers(node, path=""):
    """Dotted paths of every node offered with the type ``number``."""
    found = []
    if not isinstance(node, dict):
        return found
    kind = node.get("type")
    if kind == "number" or (isinstance(kind, list) and "number" in kind):
        found.append(path or "<root>")
    for name, sub in (node.get("properties") or {}).items():
        found += _numbers(sub, f"{path}.{name}" if path else name)
    items = node.get("items")
    if isinstance(items, dict):
        found += _numbers(items, path)
    for key in ("anyOf", "oneOf", "allOf"):
        for index, sub in enumerate(node.get(key) or []):
            found += _numbers(sub, f"{path}#{index}" if path else f"#{index}")
    return found


def test_line_offers_seven_new_fields_with_their_words():
    line = books.offered_line_schema()
    assert line["required"] == ["quantity", "rate"]
    assert line["properties"]["item"].get("description") == "The item name exactly as the owner said it."
    for name, words in LINE_DESCRIPTIONS.items():
        assert line["properties"][name]["description"] == words, name


def test_count_is_an_integer():
    line = books.offered_line_schema()
    assert line["properties"]["serial_count"]["type"] == "integer"


def test_model_and_server_see_the_new_fields(made):
    eng, owner = made
    names = {tool["function"]["name"] for tool in door.tools(eng, owner)}
    assert "record_goods_received" in names
    schemas = {tool["function"]["name"]: tool["function"]["parameters"]
               for tool in door.tools(eng, owner)}
    seen = schemas["record_goods_received"]["properties"]["lines"]["items"]["properties"]
    for name in LINE_DESCRIPTIONS:
        assert name in seen, name
    over_server = books.mcp_schemas(eng, owner)["record_goods_received"]
    there = over_server["properties"]["lines"]["items"]["properties"]
    for name in LINE_DESCRIPTIONS:
        assert there[name]["description"] == LINE_DESCRIPTIONS[name], name
    assert there["quantity"]["type"] == "string"
    assert there["rate"]["type"] == "string"
    assert there["serial_count"]["type"] == "integer"
    assert _numbers(over_server) == []


def _line(**over):
    fields = {"item": "Copper Wire", "quantity": "10", "rate": "20.00"}
    fields.update(over)
    return fields


def test_neither_item_nor_scan_names_the_item_field(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Copper Wire")
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "lines": [{"quantity": "10", "rate": "20.00"}]})
    assert out["code"] == "item_or_scan_required", out
    assert out["field"] == "lines.0.item", out


def test_unknown_item_on_line_two_names_that_line(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Copper Wire")
    out = books.refuse(eng, owner, {"supplier": books.SUPPLIER, "settlement": "still_owed",
                                    "lines": [_line(), _line(item="No Such Thing")]})
    assert out["code"] == "item_unknown", out
    assert out["field"] == "lines.1.item", out
