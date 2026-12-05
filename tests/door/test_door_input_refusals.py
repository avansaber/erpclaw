"""A refusal an input check raises while the door reads a request's fields is answered as a refusal.

Pydantic wraps only ValueError and AssertionError from a validator; a Refusal passes through unwrapped,
so the door answers it itself: its code, text, field and choices, nothing written and no card. A field
that fails a plain type check still answers invalid_field.
"""
from __future__ import annotations

from erpclaw_core import door

from bookdiff import assert_changes, snapshot


def _act(engine, action: str, fields: dict) -> dict:
    return door.act(engine, action, fields, door.person(engine))


def test_reorder_quantity_zero_is_answered_as_its_refusal(engine):
    before = snapshot(engine)
    answer = _act(engine, "set_reorder_level", {"item": "Copper Wire", "level": "20", "quantity": "0"})
    assert answer == {"kind": "refusal", "action": "set_reorder_level", "code": "reorder_no_quantity",
                      "field": "quantity", "text": "Please set a reorder quantity.",
                      "choices": [], "next_action": None}
    assert_changes(before, snapshot(engine), {})


def test_negative_count_is_answered_as_its_refusal(engine):
    before = snapshot(engine)
    answer = _act(engine, "record_stock_count", {"lines": [{"item": "Copper Wire", "counted": "-3"}]})
    assert answer == {"kind": "refusal", "action": "record_stock_count", "code": "count_negative",
                      "field": None, "text": "A count can't be below zero.",
                      "choices": [], "next_action": None}
    assert_changes(before, snapshot(engine), {})


def test_a_field_of_the_wrong_type_still_answers_invalid_field(engine):
    before = snapshot(engine)
    answer = _act(engine, "set_reorder_level", {"item": ["Copper Wire"], "level": "20", "quantity": "5"})
    assert (answer["kind"], answer["code"], answer["field"]) == ("refusal", "invalid_field", "item")
    assert answer["text"].startswith("item: ")
    assert_changes(before, snapshot(engine), {})
