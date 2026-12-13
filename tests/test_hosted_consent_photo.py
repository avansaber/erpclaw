"""Every hosted consent card names photos, and a consent given under the wording before it no longer matches.

A receipt photo added to a message leaves for the model's provider, each time only after the person says so; the
consent card says so on every route, and the new wording asks each person once more.
"""
from __future__ import annotations

import pytest

from erpclaw_core import hosted_consent
from erpclaw_core.hosted_consent import (TEXT, WORDING_VERSION, card_words, consent_matches_route,
                                         route_fields, route_for_request)

PHOTO = ("A photo you add to a message, such as a receipt, is sent to the model's provider too, each time only "
         "after you say so.")


@pytest.mark.parametrize("provider,model", [("anthropic", "claude-sonnet-5-5"),
                                            ("openrouter", "qwen/qwen3.5-9b"),
                                            ("muse", "muse-spark-1.3")])
def test_every_consent_card_names_photos(provider, model):
    assert TEXT["photo"] == PHOTO
    route = route_for_request(provider, model)
    words = card_words(route)
    assert PHOTO in words
    assert words.index(PHOTO) == words.index(TEXT["guard"]) - 1


def test_the_wording_is_version_3_and_a_version_2_consent_asks_again():
    assert WORDING_VERSION == "3"
    route = route_for_request("anthropic", "claude-sonnet-5-5")
    assert route["wording_version"] == "3"
    old = route_fields(route["profile_name"], route["provider"], route["model_id"], route["endpoint_host"],
                       route_version=route["route_version"], retention_version=route["retention_version"],
                       wording_version="2")
    given = dict(old, status="live")
    assert not consent_matches_route(given, route)
    assert consent_matches_route(dict(route, status="live"), route)
    assert hosted_consent.WORDING_VERSION == route["wording_version"]
