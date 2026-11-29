"""(rule 8): export_books offers its areas, and area_unknown lists them as choices.

The offered schema of `export_books` carries the areas the export has as the
enum of the `areas` items (from AREAS), and an unknown area refuses
`area_unknown` with every area as a choice.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_export.areas import AREAS
from erpclaw_export.export import ExportBooksInput, _checked_areas

TODAY = "2026-11-15"

AREAS_TEXT = ("The areas that the owner named, as said. "
              "The tool refuses an area that it does not have.")


def _offered_parameters(action):
    """The JSON schema the model sees for one action: what `door.tools` serves."""
    load_plugins()
    return REGISTRY.contracts[action].tool_schema()["function"]["parameters"]


def test_offered_areas_items_carry_the_areas_as_enum():
    params = _offered_parameters("export_books")
    assert params["properties"]["areas"]["items"]["enum"] == list(AREAS)
    assert params["properties"]["areas"]["description"] == AREAS_TEXT


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Export Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def test_unknown_area_refuses_with_every_area_as_a_choice(books):
    eng, owner = books
    read = door.act(eng, "export_books", {"areas": ["nope"]}, owner)
    assert read["kind"] == "refusal", read
    assert read["code"] == "area_unknown"
    assert read["text"] == "ERPClaw has no export area called nope."
    assert [choice["label"] for choice in read["choices"]] == list(AREAS)


def test_unknown_area_refusal_carries_options_and_choices():
    with pytest.raises(Refusal) as caught:
        _checked_areas(ExportBooksInput.model_validate({"areas": ["journal", "nope"]}))
    assert caught.value.code == "area_unknown"
    assert caught.value.message == "ERPClaw has no export area called nope."
    assert caught.value.options == list(AREAS)
    assert caught.value.data["choices"] == [{"label": area, "ref": area} for area in AREAS]
