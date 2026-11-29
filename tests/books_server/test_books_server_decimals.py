"""The books server offers decimals as text, never as numbers.

A field offered as ``number`` comes back as a float, which the door refuses
with ``not_exact``. Whole numbers the door reads as integers stay integers.
"""
from __future__ import annotations

import asyncio
import json

from mcp import Client

from erpclaw_core import door
from erpclaw_core.plugins import disable_plugin, install_plugin
from test_books_server_helpers import build_open, meta, newest_card, tool_payload

#: The sentence every decimal-text field carries in its description.
DECIMAL_TEXT = "a decimal number as text, for example 48.75"

#: action -> dotted paths of the fields the door reads as exact decimals.
DECIMALS = {
    "record_payment": ["amount"],
    "create_invoice": ["items.quantity"],
    "create_sales_order": ["items.quantity"],
    "deliver_order": ["items.quantity"],
    "create_credit_note": ["items.quantity"],
    "record_opening_stock": ["lines.quantity", "lines.rate"],
    "record_stock_count": ["lines.counted", "lines.rate"],
    "record_goods_received": ["lines.quantity", "lines.rate"],
    "write_off_stock": ["quantity"],
}

#: action -> dotted paths of the fields the door reads as whole numbers.
INTEGERS = {
    "list_customers": ["page"],
    "list_suppliers": ["page"],
    "list_items": ["page"],
    "set_up_company": ["fiscal_year_start_month"],
    "get_metric": ["period.year"],
    "create_credit_note": ["items.line"],
    "update_email_sender": ["port"],
}


def _email_on(engine) -> None:
    """The mail plugin on (one mail connector per books): every action offered."""
    with engine.begin() as conn:
        disable_plugin(conn, "email_folder")
    install_plugin(engine, "email")


def _fields(schema: dict) -> dict:
    """Every property node of a schema by dotted path, through arrays and unions."""

    def visit(node, path: str, out: dict) -> None:
        if not isinstance(node, dict):
            return
        items = node.get("items")
        if isinstance(items, dict):
            visit(items, path, out)
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, sub in properties.items():
                key = f"{path}.{name}" if path else name
                out[key] = sub
                visit(sub, key, out)
        for key in ("anyOf", "oneOf"):
            branches = node.get(key)
            if isinstance(branches, list):
                for sub in branches:
                    visit(sub, path, out)

    out: dict = {}
    visit(schema, "", out)
    return out


def _numbers(schema: dict) -> list[str]:
    """Dotted paths of every node a schema offers with the type ``number``."""
    found: list[str] = []

    def visit(node, path: str) -> None:
        if isinstance(node, list):
            for sub in node:
                visit(sub, path)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("type")
        if kind == "number" or (isinstance(kind, list) and "number" in kind):
            found.append(path or "<root>")
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, sub in properties.items():
                visit(sub, f"{path}.{name}" if path else name)
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), (dict, list)):
                visit(node[key], path)
        for key in ("anyOf", "oneOf", "allOf"):
            branches = node.get(key)
            if isinstance(branches, list):
                for index, sub in enumerate(branches):
                    visit(sub, f"{path}#{index}" if path else f"#{index}")

    visit(schema, "")
    return found


async def _offered(built) -> dict:
    async with Client(built.mcp_server, mode="legacy") as client:
        listed = await client.list_tools()
    return {tool.name: tool.input_schema for tool in listed.tools}


def test_no_offered_schema_holds_number(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        assert "update_email_sender" in offered
        bad = [f"{name}:{path}" for name, schema in sorted(offered.items())
               for path in _numbers(schema)]
        assert bad == []

    asyncio.run(scenario())


def test_decimal_fields_are_offered_as_text(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        for name, paths in DECIMALS.items():
            fields = _fields(offered[name])
            for path in paths:
                node = fields[path]
                assert node.get("type") == "string", (name, path, node)
                assert DECIMAL_TEXT not in node.get("description", ""), (name, path, node)
        kept = _fields(offered["record_payment"])["amount"].get("description", "")
        assert "Amount received, exactly as the owner said." in kept

    asyncio.run(scenario())


def test_integer_fields_stay_integer(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        for name, paths in INTEGERS.items():
            fields = _fields(offered[name])
            for path in paths:
                assert fields[path].get("type") == "integer", (name, path, fields[path])

    asyncio.run(scenario())


def test_record_payment_text_amount_makes_card(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool(
                "record_payment",
                {"customer": "Wayne Enterprises", "amount": "48.75", "oldest_first": True},
                meta=meta("s-decimals"))
        out = tool_payload(result)
        assert out["kind"] == "card_waits", out
        card = newest_card(built, "s-decimals")
        assert card is not None and card.action == "record_payment"
        assert card.card["fields"]["amount"] == "48.75"
        assert "48.75" in json.dumps(card.card["books"])

    asyncio.run(scenario())
