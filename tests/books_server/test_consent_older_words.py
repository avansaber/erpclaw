"""A consent card whose words are older than the words of now never becomes the live consent.

One owner on real books. A card made while the books had the words before (the books were updated while it
waited) is refused at its Yes with one sentence, and nothing changes: the consent of the words now stays live, and
no consent of the older words is written. A second Yes gives the same sentence. A Yes on a newer card of the same
model and address ends the older card in the books and on its page with the same sentence, so it does not end in
silence. A No on an older card is a plain No.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import select

from erpclaw_core import approvals, door, hosted_consent
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import consent_matches_route, live_consent, route_fields, route_for_request
from erpclaw_core.plugins import REGISTRY
from test_books_server_consent_cards import _approve, _consent_cards
from test_books_server_helpers import build_open, tool_payload
from test_books_server_route_consent import ADDRESS, _call, _company_id, _route_meta, _sign_in_owner, _unmark

SENTENCE = "The words of this consent changed. Ask again, and a new card comes."
ROUTE = "anthropic/claude-sonnet-5-5"


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


def _now_route() -> dict:
    return route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)


def _older_route() -> dict:
    now = _now_route()
    return route_fields(now["profile_name"], now["provider"], now["model_id"], now["endpoint_host"],
                        route_version=now["route_version"], retention_version=now["retention_version"],
                        wording_version=str(int(now["wording_version"]) - 1))


def _propose(engine, route: dict, monkeypatch):
    """A consent card as the books made it while `route`'s words were the words of the books."""
    with monkeypatch.context() as patch:
        patch.setattr(hosted_consent, "WORDING_VERSION", route["wording_version"])
        card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(route))
    assert card.status == "card", card
    return card


def _rows(engine) -> list[tuple[str, str]]:
    with engine.connect() as conn:
        return sorted(conn.execute(select(m.hosted_books_consent.c.wording_version,
                                          m.hosted_books_consent.c.status)).all())


def _approval(engine, approval_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.approval).where(m.approval.c.id == approval_id)).mappings().one())


def test_a_yes_on_a_card_of_older_words_saves_nothing_and_keeps_the_consent_of_now(real_books, monkeypatch):
    now, older = _now_route(), _older_route()
    older_card = _propose(real_books, older, monkeypatch)
    given = _propose(real_books, now, monkeypatch)
    assert approvals.approve(real_books, given.approval_id, given.digest).status == "committed"
    assert _rows(real_books) == [(now["wording_version"], "live")]

    for _ in range(2):  # the second Yes gives the stored end, the same sentence
        out = approvals.approve(real_books, older_card.approval_id, older_card.digest)
        assert (out.status, out.text) == ("superseded", SENTENCE), out
        assert door._refusal_from_outcome("consent_hosted_model", out)["code"] == "consent_unavailable"
    ended = _approval(real_books, older_card.approval_id)
    assert ended["status"] == "superseded" and ended["approved_by"] is None, ended
    assert json.loads(ended["decision_json"])["text"] == SENTENCE
    assert _rows(real_books) == [(now["wording_version"], "live")]
    with real_books.connect() as conn:
        assert consent_matches_route(live_consent(conn, _company_id(real_books), now), now)


def test_a_card_of_older_words_alone_never_becomes_the_consent(real_books, monkeypatch):
    older_card = _propose(real_books, _older_route(), monkeypatch)
    out = approvals.approve(real_books, older_card.approval_id, older_card.digest)
    assert (out.status, out.text) == ("superseded", SENTENCE), out
    assert _rows(real_books) == []


def test_a_no_on_a_card_of_older_words_is_a_plain_no(real_books, monkeypatch):
    older_card = _propose(real_books, _older_route(), monkeypatch)
    assert approvals.decline(real_books, older_card.approval_id).status == "declined"
    assert _rows(real_books) == []


def test_a_yes_on_the_newer_card_ends_the_older_card_with_the_same_words(real_books, monkeypatch):
    now = _now_route()

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            async def check():
                return tool_payload(await client.call_tool(
                    "check_consent", {}, meta=_route_meta("s-older", ROUTE)))

            # the card of the words before, made before the books were updated; then the card of the words now
            with monkeypatch.context() as patch:
                patch.setattr(hosted_consent, "WORDING_VERSION", _older_route()["wording_version"])
                assert (await check())["kind"] == "card_waits"
            assert (await check())["kind"] == "card_waits"
            older, newer = sorted(_consent_cards(built, "s-older"), key=lambda c: c.seq)
            assert older.card["fields"]["wording_version"] == _older_route()["wording_version"]
            assert newer.card["fields"]["wording_version"] == now["wording_version"]
            assert older.state == newer.state == "waits"

            cookies = await _sign_in_owner(real_books, built.app)
            assert (await _approve(built.app, cookies, newer.page_token))["state"] == "posted"
            # the older card ended with the Yes, in the books and on its page, with the sentence
            ended = _approval(real_books, older.card_id)
            assert ended["status"] == "superseded", ended
            assert json.loads(ended["decision_json"])["text"] == SENTENCE
            assert older.state == "refused"
            status, _, body = await _call(built.app, "GET", f"/api/cards/{older.page_token}", None, cookies)
            shown = json.loads(body.decode())
            assert status == 200 and (shown["state"], shown["text"]) == ("refused", SENTENCE), shown
            status, _, page = await _call(built.app, "GET", f"/a/{older.page_token}", None, cookies)
            assert status == 200 and SENTENCE.encode() in page
            assert await check() == {"kind": "consent", "consent": "live"}

    asyncio.run(scenario())
    assert _rows(real_books) == [(now["wording_version"], "live")]


def test_a_yes_on_the_older_card_on_its_page_shows_the_sentence(real_books, monkeypatch):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            with monkeypatch.context() as patch:
                patch.setattr(hosted_consent, "WORDING_VERSION", _older_route()["wording_version"])
                assert tool_payload(await client.call_tool(
                    "check_consent", {}, meta=_route_meta("s-old-yes", ROUTE)))["kind"] == "card_waits"
            (older,) = _consent_cards(built, "s-old-yes")
            cookies = await _sign_in_owner(real_books, built.app)
            answer = await _approve(built.app, cookies, older.page_token)
            assert (answer["state"], answer["text"]) == ("refused", SENTENCE), answer
            # no consent: the next check makes a card of the words now
            checked = tool_payload(await client.call_tool(
                "check_consent", {}, meta=_route_meta("s-old-yes", ROUTE)))
            assert checked["kind"] == "card_waits", checked
            newest = max(_consent_cards(built, "s-old-yes"), key=lambda c: c.seq)
            assert newest.card["fields"]["wording_version"] == _now_route()["wording_version"]

    asyncio.run(scenario())
    assert _rows(real_books) == []
