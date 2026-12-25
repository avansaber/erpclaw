"""add_person says in its own words what each role may do and may not."""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY

SENTENCES = (
    "A viewer may look things up, and may not prepare or approve cards, undo, add people or change settings.",
    "A bookkeeper may prepare cards and look things up, and may not approve, undo, add people or change settings.",
    "A manager may prepare and approve cards, undo, close periods, export and look things up, and may not add "
    "people or change settings.",
    "An owner may do everything, and nothing is blocked.")


def test_the_description_and_the_role_field_say_what_each_role_may_and_may_not(engine):
    contract = REGISTRY.contracts["add_person"]
    for sentence in SENTENCES:
        assert sentence in contract.description
    role = contract.tool_schema()["function"]["parameters"]["properties"]["role"]
    for sentence in SENTENCES:
        assert sentence in role["description"]
