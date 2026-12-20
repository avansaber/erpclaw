"""No field of the door is hidden from the model by accident.

For every offered action, each field of the door's input model is in the
schema the server offers, or it is in HIDDEN with the reason why the model
must not send it. A hidden field without a reason here fails; so does a
listed field that is offered after all.
"""
from __future__ import annotations

import asyncio
from typing import get_args

from mcp import Client
from pydantic import BaseModel

from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY, disable_plugin, enabled_plugins, install_plugin
from test_books_server_helpers import build_open

#: (action, dotted field path) -> why the model must not send it.
HIDDEN = {
    ("create_invoice", "order"): "the model invoices the items the owner names; billing a sales order by number is not offered.",
}


def _nested_models(annotation) -> list:
    """Every input model an annotation names, through optionals and lists."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    out = []
    for arg in get_args(annotation):
        out += _nested_models(arg)
    return out


def _properties(node) -> dict:
    """A schema node's properties, through arrays and unions."""
    if not isinstance(node, dict):
        return {}
    items = node.get("items")
    if isinstance(items, dict):
        return _properties(items)
    found = dict(node.get("properties") or {})
    for key in ("anyOf", "oneOf"):
        branches = node.get(key)
        if isinstance(branches, list):
            for branch in branches:
                for name, sub in _properties(branch).items():
                    found.setdefault(name, sub)
    return found


def _missing(model, schema, path: str = "") -> list[str]:
    """Dotted paths of the model's fields the schema does not offer, nested models included."""
    missing = []
    for name, field in model.model_fields.items():
        here = f"{path}.{name}" if path else name
        sub = _properties(schema).get(field.alias or name)  # a field the model names by its alias (from_ as "from")
        if sub is None:
            missing.append(here)
            continue
        for nested in _nested_models(field.annotation):
            if nested is not model:
                missing += _missing(nested, sub, here)
    return missing


def test_every_door_field_is_offered_or_listed(engine):
    async def scenario():
        with engine.begin() as conn:
            disable_plugin(conn, "email_folder")
        install_plugin(engine, "email")
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            listed = await client.list_tools()
        offered = {tool.name: tool.input_schema for tool in listed.tools
                   if tool.name != "get_approval_status"}
        with engine.connect() as conn:
            enabled = enabled_plugins(conn)
        expected = {name for name, contract in REGISTRY.contracts.items()
                    if not contract.planned and REGISTRY.contract_plugin.get(name) in enabled}
        expected.discard("consent_hosted_model")  # the door never offers it
        expected.discard("withdraw_hosted_consent")  # offered only on books that ask for a consent (no mark)
        expected.discard("add_app")  # offered only while a checked app candidate waits
        if all(name == "core" or name in enabled for name in REGISTRY.order):
            expected.discard("switch_on_plugin")  # nothing is switched off
        assert set(offered) == expected
        problems = [f"{name}.{path}" for name, schema in sorted(offered.items())
                    for path in _missing(REGISTRY.contracts[name].input_model, schema)
                    if (name, path) not in HIDDEN]
        assert problems == []
        stale = sorted(f"{name}.{path}" for name, path in HIDDEN if name in offered and path not in _missing(
            REGISTRY.contracts[name].input_model, offered[name]))
        assert stale == []

    asyncio.run(scenario())
