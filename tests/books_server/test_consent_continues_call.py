"""A consent answered Yes on the page inside the same tool call lets that
call go on.

On books with no test mark, a call whose route has no live consent waits
for the page answer on the consent card. When the answer is Yes, the same
call runs the action it asked for at once and returns that action's result
alone; the consent stands in the approval record. A No ends the call with
the decline outcome and the action never runs. A person who may not approve
the consent gets the waits-for-another-person answer at once.

Two conversations that ask for the same model and address each get their own
consent card. A Yes on one ends the other with its own words, and both calls
go on at once with their own action. A No ends its own card only: the other
still waits, and its call goes on after a Yes on it. A Yes on a card of the
older words of the same model and address gives a consent that does not cover
the new route, so it leaves the new card waiting; when a withdrawal then ends
that card, its call ends too and never goes on.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, approvals, consent_withdrawal, door, hosted_consent
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import TEXT, live_consent, route_fields, route_for_request
from erpclaw_core.plugins import REGISTRY
from test_books_server_helpers import (Elicitation, build_open, newest_card,
                                       tool_payload, wait_for)
from test_books_server_route_consent import (ADDRESS, _call, _company_id, _route_meta,
                                             _sign_in_owner, _unmark)

ROUTE = "anthropic/claude-sonnet-5-5"


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)
    return engine


async def _answer_on_page(app, cookies, token, word):
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", None, cookies)
    assert status == 200, payload.decode()
    shown = json.loads(payload.decode())
    status, _, payload = await _call(
        app, "POST", f"/api/cards/{token}/{word}",
        {"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload.decode())


async def _yes_on_page(app, cookies, token):
    answered = await _answer_on_page(app, cookies, token, "yes")
    assert answered["state"] == "posted", answered
    return answered


def test_a_same_call_consent_yes_runs_the_read(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-continue-read", ROUTE)))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-continue-read")
            assert card is not None and card.action == "consent_hosted_model"
            cookies = await _sign_in_owner(real_books, built.app)
            await _yes_on_page(built.app, cookies, card.page_token)
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "read", out
        assert out["data"]["value"] == "4870.00", out
        assert "consent" not in json.dumps(out), out
        assert len(elicit.requests) == 1
        with real_books.connect() as conn:
            consent = live_consent(conn, _company_id(real_books),
                                   route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert consent is not None

    asyncio.run(scenario())


def test_a_same_call_consent_yes_runs_the_write(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "add_customer", {"name": "Continued Customer"},
                meta=_route_meta("s-continue-write", ROUTE)))
            await wait_for(lambda: elicit.requests)
            consent_card = newest_card(built, "s-continue-write")
            assert consent_card is not None
            assert consent_card.action == "consent_hosted_model"
            cookies = await _sign_in_owner(real_books, built.app)
            await _yes_on_page(built.app, cookies, consent_card.page_token)
            # The call goes on at once: the write makes its own card and asks
            # for its own page answer before the call returns.
            await wait_for(lambda: len(elicit.requests) >= 2 or task.done())
            assert len(elicit.requests) == 2
            write_card = newest_card(built, "s-continue-write")
            assert write_card is not None and write_card.action == "add_customer"
            assert write_card.page_token != consent_card.page_token
            await _yes_on_page(built.app, cookies, write_card.page_token)
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "posted", out
        assert out["action"] == "add_customer", out
        with real_books.connect() as conn:
            consent = live_consent(conn, _company_id(real_books),
                                   route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS))
            assert consent is not None

    asyncio.run(scenario())


def test_a_consent_decline_runs_nothing(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-consent-decline", ROUTE)))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-consent-decline")
            assert card is not None and card.action == "consent_hosted_model"
            cookies = await _sign_in_owner(real_books, built.app)
            answered = await _answer_on_page(built.app, cookies, card.page_token, "no")
            assert answered["state"] == "declined", answered
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "declined", out
        assert out["action"] == "consent_hosted_model", out
        assert "4870" not in json.dumps(out), out
        assert len(elicit.requests) == 1
        with real_books.connect() as conn:
            assert live_consent(conn, _company_id(real_books),
                                route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)) is None

    asyncio.run(scenario())


async def _two_waiting_reads(built, client, elicit):
    """A read in each of two conversations for the same route, both waiting on their own consent card."""
    first = asyncio.ensure_future(client.call_tool(
        "get_metric", {"metric": "receivables"}, meta=_route_meta("s-two-first", ROUTE)))
    await wait_for(lambda: len(elicit.requests) == 1)
    second = asyncio.ensure_future(client.call_tool(
        "get_metric", {"metric": "receivables"}, meta=_route_meta("s-two-second", ROUTE)))
    await wait_for(lambda: len(elicit.requests) == 2)
    first_card, second_card = newest_card(built, "s-two-first"), newest_card(built, "s-two-second")
    assert first_card.action == second_card.action == "consent_hosted_model"
    assert first_card.card_id != second_card.card_id
    assert first_card.state == second_card.state == "waits"
    return (first, first_card), (second, second_card)


def _approval_row(engine, card_id: str) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().one())


def _live_rows(engine) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.hosted_books_consent.c.approval_id).where(
            m.hosted_books_consent.c.status == "live")).all())


def test_a_yes_on_one_conversations_card_lets_both_calls_go_on(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            (first, first_card), (second, second_card) = await _two_waiting_reads(built, client, elicit)
            cookies = await _sign_in_owner(real_books, built.app)
            await _yes_on_page(built.app, cookies, second_card.page_token)
            outs = [tool_payload(await asyncio.wait_for(task, 15)) for task in (first, second)]
            # the other card ended with the Yes, in the books and on the page
            ended = _approval_row(real_books, first_card.card_id)
            assert ended["status"] == "superseded", ended
            assert json.loads(ended["decision_json"])["text"] == TEXT["given_elsewhere"]
            assert first_card.state == "replaced"
            assert (await _call(built.app, "GET", f"/api/cards/{first_card.page_token}",
                                None, cookies))[0] == 200
        for out in outs:
            assert out["kind"] == "read", out
            assert out["data"]["value"] == "4870.00", out
            assert "consent" not in json.dumps(out), out
        assert len(elicit.requests) == 2
        assert _approval_row(real_books, second_card.card_id)["status"] == "consumed"
        assert _live_rows(real_books) == 1

    asyncio.run(scenario())


def test_a_no_on_one_conversations_card_leaves_the_other_waiting(real_books):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            (first, first_card), (second, second_card) = await _two_waiting_reads(built, client, elicit)
            cookies = await _sign_in_owner(real_books, built.app)
            answered = await _answer_on_page(built.app, cookies, second_card.page_token, "no")
            assert answered["state"] == "declined", answered
            declined = tool_payload(await asyncio.wait_for(second, 15))
            assert declined["kind"] == "declined" and declined["action"] == "consent_hosted_model", declined
            assert "4870" not in json.dumps(declined), declined
            # the first card still waits, and so does its call
            assert first_card.state == "waits"
            assert _approval_row(real_books, first_card.card_id)["status"] == "pending"
            await asyncio.sleep(0.2)
            assert not first.done()
            await _yes_on_page(built.app, cookies, first_card.page_token)
            out = tool_payload(await asyncio.wait_for(first, 15))
        assert out["kind"] == "read" and out["data"]["value"] == "4870.00", out
        assert _live_rows(real_books) == 1

    asyncio.run(scenario())


def _give_older_words_consent(engine, monkeypatch) -> None:
    """A consent for the same model and address under the words before: it does not cover the route of today. It
    was given while those words were the words of the books (a card of older words is refused at its Yes)."""
    route = route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)
    older = route_fields(route["profile_name"], route["provider"], route["model_id"], route["endpoint_host"],
                         route_version=route["route_version"], retention_version=route["retention_version"],
                         wording_version=str(int(route["wording_version"]) - 1))
    assert older["route_digest"] != route["route_digest"]
    with monkeypatch.context() as patch:
        patch.setattr(hosted_consent, "WORDING_VERSION", older["wording_version"])
        card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(older))
        assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"


def test_a_card_ended_by_a_withdrawal_ends_its_waiting_call(real_books, monkeypatch):
    async def scenario():
        owner = door.person(real_books)
        built = build_open(real_books, owner, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=_route_meta("s-older", ROUTE)))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-older")
            assert card is not None and card.action == "consent_hosted_model"

            # a Yes under the older words covers another route: this card and its call still wait
            _give_older_words_consent(real_books, monkeypatch)
            assert _live_rows(real_books) == 1
            assert _approval_row(real_books, card.card_id)["status"] == "pending"
            await asyncio.sleep(0.2)
            assert card.state == "waits" and not task.done()

            # the withdrawal of that consent ends every waiting card of the model and address, this one too
            cookies = await _sign_in_owner(real_books, built.app)
            status, _, payload = await _call(built.app, "POST", "/api/consents/withdraw",
                                             {"csrf": cookies["erpclaw_csrf"], "provider": "anthropic",
                                              "model": "claude-sonnet-5-5"}, cookies)
            assert status == 200, payload.decode()
            withdrawal = json.loads(payload.decode())["link"].rsplit("/", 1)[-1]
            assert (await _answer_on_page(built.app, cookies, withdrawal, "yes"))["state"] == "posted"
            out = tool_payload(await asyncio.wait_for(task, 15))
        assert out["kind"] == "refusal" and out["code"] == "superseded", out
        assert out["text"] == consent_withdrawal.TEXT["card_ended"], out
        assert "4870" not in json.dumps(out), out
        assert card.state == "replaced"
        assert _approval_row(real_books, card.card_id)["status"] == "superseded"
        assert _live_rows(real_books) == 0

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_another_persons_consent_waits(real_books):
    with real_books.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Mgr", ["view", "draft", "approve", "post"],
                                     [company])

    async def scenario():
        mgr = door.person(real_books, "Mgr")
        built = build_open(real_books, mgr, open_page=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=_route_meta("s-consent-another", ROUTE)))
        assert out == {"kind": "card_waits", "action": "consent_hosted_model",
                       "waits_for": "another person",
                       "text": "The card is ready. It waits for a person who may approve it."}, out
        assert "4870" not in json.dumps(out), out
        assert elicit.requests == []
        with real_books.connect() as conn:
            assert live_consent(conn, _company_id(real_books),
                                route_for_request("anthropic", "claude-sonnet-5-5", endpoint=ADDRESS)) is None

    asyncio.run(scenario())
