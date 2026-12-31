"""The hosted-model consent card says that nothing goes to the provider before the Yes, and a consent given under
the words before it asks again.

One owner on real books. A consent given under wording version 10 no longer covers its route: the chat program's
check before its request gets the consent card again, and so does the books gate, with no books data. The card says
that nothing goes to the provider until the person approves, what they type and a photo or file included, and it
names each way in that checks before every request (the chat page, the full-screen chat, and the run, mini and acp
commands). It says which password and key formats the check covers in typed text, books results and changes, in
upload names and client IDs, and that it reads every row of a move-in file; photo and PDF contents are unchecked.
It says that the books do not know how long the provider keeps what is sent. Approved on the page, the version 11
consent counts: the check answers live, the same route reads, the version 10 row is withdrawn, and a
change that holds a recognized password is refused with the stated words. A provider that
passes the request on gets the same words after its own sentence.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import select

from erpclaw_core import approvals, door, hosted_consent
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import TEXT, consent_matches_route, live_consent, route_fields, route_for_request
from erpclaw_core.plugins import REGISTRY
from test_books_server_consent_cards import _approve, _consent_cards, _metric
from test_books_server_helpers import build_open, tool_payload
from test_books_server_route_consent import ADDRESS, _company_id, _route_meta, _sign_in_owner, _unmark

ANTHROPIC_ROUTE = "anthropic/claude-sonnet-5-5"
OPENROUTER_ROUTE = "openrouter/qwen/qwen3.5-9b"
BOOKS_DATA = ("Stark", "4870", "3170", "INV-")

ANTHROPIC_WORDS = [
    "To answer you, Claude Sonnet 5.5 from Anthropic reads the parts of your books that each question needs: names, "
    "amounts, dates and documents. That data goes to Anthropic, and its own terms apply to it.",
    "Nothing goes to Anthropic until you approve: not what you type, not a photo or file you add, and not your "
    "books' answers to Claude Sonnet 5.5. The chat page, the full-screen chat, and the erpclaw run, mini and acp "
    "commands all check for your approval before every request.",
]
OPENROUTER_WORDS = [
    "To answer you, Qwen3.5 9B from OpenRouter reads the parts of your books that each question needs: names, "
    "amounts, dates and documents. That data goes to OpenRouter, and its own terms apply to it. "
    "OpenRouter passes the request on to the model's own provider.",
    "Nothing goes to OpenRouter until you approve: not what you type, not a photo or file you add, and not your "
    "books' answers to Qwen3.5 9B. The chat page, the full-screen chat, and the erpclaw run, mini and acp commands "
    "all check for your approval before every request.",
]
FACTS = [
    "A photo you add to a message, such as a receipt, is sent to the model's provider too, each time only after you "
    "say so.",
    "We check key formats in chat, full-screen file searches, queued edits, upload names, client IDs, "
    "books replies and OpenAI Chat requests. For a move-in file, the check reads every row. "
    "A photo or PDF you attach may be sent without this check. "
    "Give a key only in the secure field, never in the chat.",
    "What is sent to the model's provider can't be recalled.",
    "On updated books, someone who can approve this consent can withdraw it on the signed-in Waiting page. "
    "Real books ask again at the next check for this connection. Books marked for tests or demos skip that check.",
    "If you decline, the assistant cannot use this model with your books.",
    "These books do not know how long the provider keeps what is sent. Look in the provider's own terms.",
]
OLD_PROMISES = ("withdraw_hosted_consent", "stop this", "as soon as you send", "only after you approve", "blocked before sending",
                "After setup", "usual formats")
REFUSED = ("That change holds something shaped like a password or key, so nothing was saved. Give a key only in the "
           "secure field, never in the chat.")


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


def _give_version_10_consent(engine, monkeypatch) -> dict:
    """A consent for the Anthropic route as the books held it under the words before: given while those words were
    the words of the books (a card of older words is refused at its Yes)."""
    old = route_fields("hosted", "anthropic", "claude-sonnet-5-5", ADDRESS, wording_version="10")
    with monkeypatch.context() as patch:
        patch.setattr(hosted_consent, "WORDING_VERSION", "10")
        card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(old))
        assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    return old


def _route_rows(engine) -> list[tuple[str, str]]:
    with engine.connect() as conn:
        return sorted(conn.execute(select(m.hosted_books_consent.c.wording_version, m.hosted_books_consent.c.status)
                                   .where(m.hosted_books_consent.c.model_id == "claude-sonnet-5-5")).all())


def _books(card) -> list[str]:
    return [entry["text"] for entry in card.card["books"]]


def test_version_11_asks_again_and_the_card_says_nothing_goes_before_the_yes(real_books, monkeypatch):
    old = _give_version_10_consent(real_books, monkeypatch)
    route = route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)
    assert route["wording_version"] == "11"
    with real_books.connect() as conn:
        given = live_consent(conn, _company_id(real_books), old)
    assert given is not None and given["wording_version"] == "10"
    assert not consent_matches_route(given, route)

    async def scenario():
        from test_consent_withdrawal import _call

        built = build_open(real_books, door.person(real_books), open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)
        status, _, page = await _call(built.app, "GET", "/waiting", cookies=cookies)
        assert status == 200 and b"Hosted model consents recorded in your books" in page
        assert b"Claude Sonnet 5.5 from Anthropic" in page
        assert b"may send to these hosted models" not in page
        async with Client(built.mcp_server, mode="legacy") as client:
            # the consent under version 10 does not count: the chat program's check gets the card again, so its
            # request waits, and so does the books gate, with no books data
            checked = tool_payload(await client.call_tool(
                "check_consent", {}, meta=_route_meta("s-words", ANTHROPIC_ROUTE)))
            assert checked["kind"] == "card_waits" and checked["action"] == "consent_hosted_model", checked
            asked = await _metric(client, "s-words", ANTHROPIC_ROUTE)
            assert asked["kind"] == "card_waits" and asked["action"] == "consent_hosted_model", asked
            assert asked["waits_for"] == "you" and "link" not in asked, asked
            assert not any(value in json.dumps([checked, asked]) for value in BOOKS_DATA)
            (card,) = _consent_cards(built, "s-words")
            assert card.card["fields"]["wording_version"] == "11"
            words = _books(card)
            assert words == ANTHROPIC_WORDS + FACTS
            assert words[2:] == [TEXT[k] for k in ("photo", "guard", "undo", "withdraw", "private",
                                                   "unknown_retention")]
            assert not any(promise in word for promise in OLD_PROMISES for word in words), words

            # approved on the page, the version 11 consent counts: the check answers live, the same route reads
            assert (await _approve(built.app, cookies, card.page_token))["state"] == "posted"
            assert tool_payload(await client.call_tool(
                "check_consent", {}, meta=_route_meta("s-words", ANTHROPIC_ROUTE))) == {
                "kind": "consent", "consent": "live"}
            reads = await _metric(client, "s-words", ANTHROPIC_ROUTE)
            assert reads["kind"] == "read" and reads["data"]["value"] == "4870.00", reads

            # the key check the card names: a change that holds a password is refused, and no card is made
            refused = tool_payload(await client.call_tool(
                "add_customer", {"name": "Acme password: hunter22"}, meta=_route_meta("s-words", ANTHROPIC_ROUTE)))
            assert refused["kind"] == "refusal" and refused["code"] == "credential_refused", refused
            assert refused["text"] == REFUSED, refused
            assert [c.action for c in built.store._cards.values()] == ["consent_hosted_model"]

            # a provider that passes the request on: its own card, the same words after its sentence
            switched = await _metric(client, "s-words", OPENROUTER_ROUTE)
            assert switched["kind"] == "card_waits" and switched["action"] == "consent_hosted_model", switched
            (other,) = [c for c in _consent_cards(built, "s-words") if c.state == "waits"]
            assert _books(other) == OPENROUTER_WORDS + FACTS

    asyncio.run(scenario())
    assert _route_rows(real_books) == [("10", "withdrawn"), ("11", "live")]
    with real_books.connect() as conn:
        assert consent_matches_route(live_consent(conn, _company_id(real_books), route), route)
