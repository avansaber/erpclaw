"""The model is offered the price and the warehouse of an invoice line.

The chat program drops every key that a closed schema does not declare, so a
stated price never reached the engine: the tool schema of `create_invoice`
offered a line with `item` and `quantity` only. A line now offers `rate` and
`warehouse` as text, and every field that a recorded trial sends for a
hooked sales or stock action is in the schema the model sees.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from erpclaw_core import db, door, setup
from erpclaw_core.plugins import REGISTRY, load_plugins

from conftest import drop_everything, empty_books


def _tests_dir():
    """The folder of recorded trials, or None when the variable is not set."""
    env = os.environ.get("ERPCLAW_ACCEPTANCE_TESTS")
    if env and Path(env).is_dir():
        return Path(env)
    return None


def _offered_parameters(action):
    """The JSON schema the model sees for one action: what `door.tools` serves."""
    load_plugins()
    return REGISTRY.contracts[action].tool_schema()["function"]["parameters"]


def test_offered_create_invoice_line_carries_rate_and_warehouse_as_text():
    schema = _offered_parameters("create_invoice")
    assert "order" in schema["properties"]
    line = schema["properties"]["items"]["items"]["properties"]
    assert {"item", "quantity", "rate", "warehouse"} <= set(line)
    for field in ("rate", "warehouse"):
        assert line[field]["type"] == "string", field
        assert line[field].get("description"), field
    assert schema["required"] == ["customer"]  # the items or the order: the books refuse neither and both


def _sent_calls(action):
    """The tool calls the trials send for one action, read from the trial files:
    each step's card fields and each accepted alternative, since the stand-in
    model sends exactly those calls."""
    tests_dir = _tests_dir()
    if tests_dir is None:
        pytest.skip("no trial folder found")
    files = sorted(tests_dir.glob("[0-9]*.json"))
    assert files, f"no trials in {tests_dir}"
    calls = []
    for path in files:
        test = json.loads(path.read_text())
        for step in test.get("steps", []):
            card = step.get("card")
            if isinstance(card, dict) and card.get("action") == action:
                calls.append(card["fields"])
            for alt in step.get("accept_any_of", []) or []:
                alt_card = alt.get("card")
                if isinstance(alt_card, dict) and alt_card.get("action") == action:
                    calls.append(alt_card["fields"])
    return calls


def test_every_field_set_1_sends_is_in_the_offered_schema():
    """For each hooked sales and stock action, every field that a recorded trial
    sends for that action is in its offered schema."""
    load_plugins()
    hooked = sorted(name for name, contract in REGISTRY.contracts.items()
                    if contract.schema_hook is not None
                    and REGISTRY.contract_plugin.get(name) in ("sales", "stock"))
    assert hooked, "no hooked sales or stock action found"
    for action in hooked:
        calls = _sent_calls(action)
        assert calls, f"the trials send no {action} call"
        schema = REGISTRY.contracts[action].tool_schema()["function"]["parameters"]
        top = schema["properties"]
        for fields in calls:
            for key, value in fields.items():
                assert key in top, f"{action}: the trials send {key!r}, not offered"
                if isinstance(value, list) and value and all(isinstance(row, dict) for row in value):
                    line = top[key]["items"]["properties"]
                    for row in value:
                        for sub in row:
                            assert sub in line, f"{action}: the trials send {key}.{sub}, not offered"


def _play(eng, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    """Made-up books with the test mark: Stark Manufacturing in USD, Acme
    Corporation, and Copper Wire at 28.00 with 60 on hand in Main Warehouse.
    Today is 2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        _play(eng, owner, "add_customer", {"name": "Acme Corporation"}, "2025-01-01", monkeypatch)
        _play(eng, owner, "add_item",
              {"name": "Copper Wire", "price": "28.00", "unit": "each", "kind": "stock",
               "valuation_method": "fifo"},
              "2025-01-01", monkeypatch)
        _play(eng, owner, "record_opening_stock",
              {"lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                          "quantity": "60", "rate": "18.00"}]},
              "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_stated_rate_reaches_the_card_through_the_door(books):
    eng, owner = books
    tools = [t for t in door.tools(eng, owner) if t["function"]["name"] == "create_invoice"]
    assert len(tools) == 1
    line = tools[0]["function"]["parameters"]["properties"]["items"]["items"]["properties"]
    assert line["rate"]["type"] == "string" and line["rate"].get("description")
    assert line["warehouse"]["type"] == "string" and line["warehouse"].get("description")
    card = door.act(eng, "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00"}]},
                    owner)
    assert card["kind"] == "card", card
    total = next(row for row in card["rows"] if row["label"] == "Total")
    assert total["amounts"] == ["56.00"]
