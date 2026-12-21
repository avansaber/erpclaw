"""The tool schema drops the "title" annotations and keeps every input that is named title."""
from __future__ import annotations

import pytest
from pydantic import Field

from erpclaw_core.contracts import Contract, Input
from erpclaw_core.plugins import REGISTRY, load_plugins

NAME = {"type": "string", "minLength": 1, "maxLength": 200}


class Line(Input):
    title: str = Field(max_length=10)
    amount: str


class Part(Input):
    title: str | None = None


class Sample(Input):
    title: str = Field(min_length=1, max_length=40, description="The heading.")
    part: Part
    spare: Part | None = None
    lines: list[Line]


def test_an_input_named_title_stays_at_every_depth():
    contract = Contract("sample_read", "sample", "read", "Read a sample.", Sample)
    part = {"type": "object", "additionalProperties": False,
            "properties": {"title": {"type": "string", "default": None}}}
    line = {"type": "object", "additionalProperties": False, "required": ["title", "amount"],
            "properties": {"title": {"type": "string", "maxLength": 10}, "amount": {"type": "string"}}}
    assert contract.tool_schema()["function"]["parameters"] == {
        "type": "object", "additionalProperties": False, "required": ["title", "part", "lines"],
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 40, "description": "The heading."},
            "part": part, "spare": {**part, "default": None},
            "lines": {"type": "array", "items": line}}}


@pytest.mark.parametrize("held", ["none", ["a", "b"], 3, None], ids=["text", "list", "number", "null"])
def test_a_key_named_properties_that_holds_no_map_is_kept_as_it_is(held):
    class Odd(Input):
        shape: dict = Field(default={"properties": held}, examples=[{"properties": held}])

    offered = Contract("sample_read", "sample", "read", "Read a sample.", Odd).tool_schema()["function"]["parameters"]
    assert offered["properties"]["shape"] == {"type": "object", "additionalProperties": True,
                                              "default": {"properties": held}, "examples": [{"properties": held}]}


def test_the_tools_with_a_title_input_offer_it_with_no_hook_of_their_own():
    load_plugins()
    for name in ("add_opportunity", "add_preventive_schedule", "change_preventive_schedule"):
        contract = REGISTRY.contracts[name]
        assert contract.schema_hook is None, name
        assert contract.tool_schema()["function"]["parameters"]["properties"]["title"] == NAME, name
