"""The consent card names the model and its company by display names.

The Details row shows the host only when it is real (never the placeholder).
Non-Muse routes hold the address the chat program sent, so the whole card holds no placeholder.
The paragraph uses display names from the provider table, with a passes-on
sentence for providers that forward the request; the card shows the
paragraph as two books entries so each fits the card bound. New routes carry
the current wording version, so a consent given under an earlier one no longer
matches.
"""
from __future__ import annotations

import json

import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal
from erpclaw_core.hosted_consent import (
    HOSTED_ENDPOINT_HOST,
    TEXT,
    WORDING_VERSION,
    consent_matches_route,
    paragraph,
    route_fields,
    route_for_request,
)
from erpclaw_core.plugins import REGISTRY


ADDRESS = "models.example.test:443"


def _propose(engine, args):
    return approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], args)


def _details(card: dict) -> str:
    for row in card["lines"]:
        if row[0] == "Details":
            return row[1]
    raise AssertionError(f"no Details row in {card['lines']!r}")


def test_non_muse_route_holds_the_address_the_chat_sent():
    route = route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)
    assert route["endpoint_host"] == ADDRESS
    assert route_for_request("openrouter", "qwen/qwen3.5-9b")["endpoint_host"] == ""  # none sent: refused
    assert route_for_request("muse", "muse-spark-1.3", endpoint="api.meta.ai:443")["endpoint_host"] == "api.meta.ai"


def test_non_muse_card_hides_placeholder_host_and_details_hold_ids(engine):
    args = route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)
    card = _propose(engine, args).card
    assert HOSTED_ENDPOINT_HOST not in json.dumps(card)
    assert _details(card) == f"{ADDRESS}, claude-sonnet-5-5, anthropic"


def test_muse_card_details_row_is_unchanged(engine):
    args = route_for_request("muse", "muse-spark-1.3", endpoint="api.meta.ai:443")
    card = _propose(engine, args).card
    assert _details(card) == "api.meta.ai, muse-spark-1.3, muse"


def test_anthropic_paragraph_uses_display_names():
    text = paragraph(route_for_request("anthropic", "claude-sonnet-5-5"))
    assert "Claude Sonnet 5.5 from Anthropic reads " in text
    assert "That data goes to Anthropic, and its own terms apply to it." in text
    assert ("Nothing goes to Anthropic until you approve: not what you type, not a photo or file you add, and not "
            "your books' answers to Claude Sonnet 5.5. The chat page, the full-screen chat, and the erpclaw run, "
            "mini and acp commands all check for your approval before every request.") in text
    assert "claude-sonnet-5-5" not in text
    assert " from anthropic " not in text


def test_openrouter_paragraph_carries_passes_on_after_second_sentence():
    text = paragraph(route_for_request("openrouter", "qwen/qwen3.5-9b"))
    assert "Qwen3.5 9B from OpenRouter reads " in text
    parts = text.split(". ")
    assert len(parts) == 5, text
    assert parts[2] == "OpenRouter passes the request on to the model's own provider", text
    assert parts[1].endswith("its own terms apply to it"), text
    assert parts[3] == ("Nothing goes to OpenRouter until you approve: not what you type, not a photo or file you "
                        "add, and not your books' answers to Qwen3.5 9B"), text
    assert parts[4] == ("The chat page, the full-screen chat, and the erpclaw run, mini and acp commands all check "
                        "for your approval before every request."), text


def test_openrouter_card_splits_the_longer_paragraph_within_bounds(engine):
    from erpclaw_core.contracts import CARD_BOOK_MAX

    args = route_for_request("openrouter", "qwen/qwen3.5-9b", endpoint=ADDRESS)
    card = _propose(engine, args).card
    books = card["books"]
    assert all(len(entry) <= CARD_BOOK_MAX for entry in books)
    assert books[0].endswith("OpenRouter passes the request on to the model's own provider.")
    assert books[1].startswith("Nothing goes to OpenRouter until you approve")
    assert books[0] + " " + books[1] == paragraph(args)
    assert books[2:] == [TEXT[k] for k in ("photo", "guard", "undo", "withdraw", "private",
                                           "unknown_retention")]
    assert _details(card) == f"{ADDRESS}, qwen/qwen3.5-9b, openrouter"


def test_ids_not_in_table_show_as_sent():
    text = paragraph(route_for_request("other-provider", "other-model"))
    assert text.startswith("To answer you, other-model from other-provider reads "), text
    assert "That data goes to other-provider, and its own terms apply to it." in text
    muse_text = paragraph(route_for_request("muse", "muse-spark-1.3"))
    assert muse_text.startswith("To answer you, muse-spark-1.3 from Meta reads "), muse_text


def test_model_table_names_haiku_and_27b():
    haiku = paragraph(route_for_request("anthropic", "claude-haiku-5-5"))
    assert "Claude Haiku 5.5 from Anthropic reads " in haiku
    big = paragraph(route_for_request("openrouter", "qwen/qwen3.5-27b"))
    assert "Qwen3.5 27B from OpenRouter reads " in big
    assert "OpenRouter passes the request on to the model's own provider." in big


def test_placeholder_host_is_still_never_shown(engine):
    args = route_fields("hosted", "anthropic", "claude-sonnet-5-5", HOSTED_ENDPOINT_HOST)
    card = _propose(engine, args).card
    assert _details(card) == "claude-sonnet-5-5, anthropic"


@pytest.mark.parametrize("host", ["localhost", "LocalHost", "not a host", "a/b"])
def test_bad_hosts_are_still_refused(engine, host):
    args = route_fields("hosted", "anthropic", "claude-sonnet-5-5", host)
    with pytest.raises(Refusal) as refused:
        _propose(engine, args)
    assert refused.value.code == "consent_unavailable"


def test_new_route_carries_version_11_and_a_version_10_consent_does_not_match():
    route = route_for_request("anthropic", "claude-sonnet-5-5")
    assert route["wording_version"] == "11"
    assert WORDING_VERSION == "11"
    assert route_fields("hosted", "anthropic", "claude-sonnet-5-5", "")["wording_version"] == "11"
    old = route_fields("hosted", "anthropic", "claude-sonnet-5-5", "", wording_version="10")
    assert old["route_digest"] != route["route_digest"]
    assert not consent_matches_route(dict(old, status="live"), route)
    assert consent_matches_route(dict(route, status="live"), route)
