"""Add a person with the role owner refuses before the card, in the words of change_person."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.administration import AddPerson
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY

from bookdiff import snapshot

WORDS = "The owner role cannot be given by card. The role is viewer, bookkeeper or manager."


def test_add_person_with_the_role_owner_refuses_before_a_card(engine):
    owner = door.person(engine)
    before = snapshot(engine)
    out = door.act(engine, "add_person", {"name": "Dana", "role": "owner"}, owner)
    assert out["kind"] == "refusal"
    assert (out["code"], out["text"]) == ("invalid_field", WORDS)
    assert out["field"] == "role"
    assert snapshot(engine) == before


def test_the_words_are_those_of_change_person():
    from erpclaw_core import people

    with pytest.raises(Refusal) as added:
        AddPerson.model_validate({"name": "Dana", "role": "owner"})
    with pytest.raises(Refusal) as changed:
        people.ChangePerson.model_validate({"name": "Dana", "role": "owner"})
    assert (added.value.code, added.value.message) == (changed.value.code, changed.value.message)
    assert added.value.message == WORDS


@pytest.mark.postgres_only("more than one person in one books file")
@pytest.mark.parametrize("role", ["viewer", "bookkeeper", "manager"])
def test_the_other_roles_still_get_a_card(engine, role):
    owner = door.person(engine)
    out = door.act(engine, "add_person", {"name": "Lee " + role, "role": role}, owner)
    assert out["kind"] == "card"
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["kind"] == "posted"
    # the same name again after the first was added: the person exists, nothing is made twice
    again = door.act(engine, "add_person", {"name": "Lee " + role, "role": role}, owner)
    assert again["kind"] == "refusal" and again["code"] == "principal_exists"


@pytest.mark.postgres_only("more than one person in one books file")
def test_a_refused_owner_can_be_asked_again_as_a_manager(engine):
    owner = door.person(engine)
    first = door.act(engine, "add_person", {"name": "Dana", "role": "owner"}, owner)
    assert first["kind"] == "refusal"
    second = door.act(engine, "add_person", {"name": "Dana", "role": "manager"}, owner)
    assert second["kind"] == "card"
    assert door.approve(engine, second["card_id"], second["digest"], owner)["kind"] == "posted"


def test_the_contract_still_lists_the_four_roles_for_the_model_to_read():
    schema = REGISTRY.contracts["add_person"].tool_schema()["function"]["parameters"]["properties"]["role"]
    assert "owner" in schema["description"]
