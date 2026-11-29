"""The decimal sentence and the card sentence are said once.

Both sentences live in the one server text (``chatside/system.md``) only:
no offered field description holds the decimal sentence, and no offered
tool description holds a form of the card sentence. The one exception is
the ``switch_on_plugin`` safety text. Every decimal field is still
offered as ``string``, and decimal ``anyOf`` branches still merge.
"""
from __future__ import annotations

import asyncio

from mcp import Client

from erpclaw_core import door
from erpclaw_core.plugins import disable_plugin, install_plugin
from test_books_server_decimals import DECIMALS, DECIMAL_TEXT
from test_books_server_helpers import build_open

#: The card sentence and its forms, as the tool descriptions carried them.
#: ``switch_on_plugin`` keeps them as its own safety text; nothing else may.
CARD_FORMS = ("approves a card", "approves before", "approves the exact")


async def _offered(built) -> dict:
    async with Client(built.mcp_server, mode="legacy") as client:
        listed = await client.list_tools()
    return {tool.name: tool for tool in listed.tools}


def _email_on(engine) -> None:
    """The mail plugin on (one mail connector per books): every action offered."""
    with engine.begin() as conn:
        disable_plugin(conn, "email_folder")
    install_plugin(engine, "email")


def _described(node, path: str = ""):
    """Every schema node with a description, as (dotted path, node)."""
    if isinstance(node, list):
        for index, sub in enumerate(node):
            yield from _described(sub, f"{path}#{index}" if path else f"#{index}")
        return
    if not isinstance(node, dict):
        return
    if node.get("description"):
        yield path or "<root>", node
    for key, value in node.items():
        if isinstance(value, (dict, list)):
            yield from _described(value, f"{path}/{key}" if path else key)


def test_no_tool_description_holds_a_card_sentence(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        assert "switch_on_plugin" in offered
        assert "The owner approves a card first." in offered["switch_on_plugin"].description
        bad = [name for name, tool in sorted(offered.items())
               if name != "switch_on_plugin"
               and any(form in (tool.description or "") for form in CARD_FORMS)]
        assert bad == []

    asyncio.run(scenario())


def test_no_field_description_holds_the_decimal_sentence(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        bad = [f"{name}:{path}" for name, tool in sorted(offered.items())
               for path, node in _described(tool.input_schema)
               if DECIMAL_TEXT in (node.get("description") or "")]
        assert bad == []

    asyncio.run(scenario())


def test_decimal_fields_are_still_offered_as_text(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))

        def fields(schema: dict) -> dict:
            found: dict = {}

            def visit(node, path: str) -> None:
                if not isinstance(node, dict):
                    return
                items = node.get("items")
                if isinstance(items, dict):
                    visit(items, path)
                properties = node.get("properties")
                if isinstance(properties, dict):
                    for key, sub in properties.items():
                        here = f"{path}.{key}" if path else key
                        found[here] = sub
                        visit(sub, here)

            visit(schema, "")
            return found

        for name, paths in DECIMALS.items():
            nodes = fields(offered[name].input_schema)
            for path in paths:
                assert nodes[path].get("type") == "string", (name, path, nodes[path])

    asyncio.run(scenario())


def test_decimal_unions_still_merge_as_before(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        schemas = {name: tool.input_schema for name, tool in offered.items()}
        amount = schemas["record_tax_payment"]["properties"]["amount"]
        assert amount.get("type") == "string" and "anyOf" not in amount, amount
        rate = schemas["add_tax_rate"]["properties"]["rate"]
        assert rate.get("type") == "string" and "anyOf" not in rate, rate
        debit = schemas["record_journal"]["properties"]["lines"]["items"]["properties"]["debit"]
        assert [branch.get("type") for branch in debit["anyOf"]] == ["string", "integer", "null"], debit

    asyncio.run(scenario())


def test_the_rest_of_each_description_stays_word_for_word(engine):
    async def scenario():
        _email_on(engine)
        offered = await _offered(build_open(engine, door.person(engine)))
        descriptions = {name: tool.description for name, tool in offered.items()}
        assert descriptions["create_invoice"].endswith("Do not ask for confirmation yourself.")
        assert descriptions["add_dimension_kind"].endswith("Naming posts nothing.")
        assert descriptions["resend_message"].endswith("only after the owner's approval.")
        assert descriptions["pay_supplier"].endswith("with the owner's approval before saving.")
        assert descriptions["import_statement"].endswith(
            "matching to the books is a separate step the owner approves.")

    asyncio.run(scenario())
