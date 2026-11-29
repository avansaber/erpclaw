"""The exchange-rates plugin passes no words to the core.

The tool schema of ``get_exchange_rate`` is pinned to the shape the action
had before ``plain=`` and ``planned_name=`` were removed from its
``Contract(...)`` call, and both of those fields are now empty.
"""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins


EXPECTED_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_exchange_rate",
        "description": "Fetch the reference exchange rate for two currency codes from Frankfurter. It is not from your books and is never posted.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "base": {
                    "description": "The base currency code, three letters, such as EUR.",
                    "maxLength": 3,
                    "minLength": 3,
                    "pattern": "^[A-Z]{3}$",
                    "type": "string",
                },
                "quote": {
                    "description": "The quote currency code, three letters, such as USD.",
                    "maxLength": 3,
                    "minLength": 3,
                    "pattern": "^[A-Z]{3}$",
                    "type": "string",
                },
                "date": {
                    "default": None,
                    "description": "The rate date as YYYY-MM-DD; defaults to the latest published.",
                    "format": "date",
                    "type": "string",
                },
            },
            "required": ["base", "quote"],
        },
    },
}


def test_tool_schema_unchanged():
    load_plugins()
    assert REGISTRY.contracts["get_exchange_rate"].tool_schema() == EXPECTED_TOOL_SCHEMA


def test_contract_passes_no_words():
    load_plugins()
    contract = REGISTRY.contracts["get_exchange_rate"]
    assert contract.plain == ""
    assert contract.planned_name == ""
