"""Set-up with no country says to ask for it, and its card warns. It still does not refuse."""
from __future__ import annotations

from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY
from test_usa_setup import _new_pending

from conftest import drop_everything

WARNING = "No country: the time zone is UTC and the chart of accounts is the short one."


def test_the_description_says_to_ask_for_the_country():
    assert "Ask the owner for the country" in REGISTRY.contracts["set_up_company"].description


def test_a_card_without_a_country_warns_and_a_card_with_one_does_not():
    for fields, warned in (({"currency": "USD", "time_zone": "UTC"}, True),
                           ({"currency": "USD", "time_zone": "UTC", "country": "DE"}, False)):
        eng, owner = _new_pending()
        try:
            card = door.act(eng, "set_up_company", {"name": "Co", **fields}, owner)
            assert card["kind"] == "card", card
            assert (WARNING in card["warnings"]) is warned
        finally:
            drop_everything(eng)
            eng.dispose()
