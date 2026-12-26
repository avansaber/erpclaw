"""The chat hears the answer of a card that waited, in the next answer of any tool.

A card whose call answered that it waits gets its answer later, on the page:
from the person who asked, or from another person. The model hears it only
when a tool speaks. So the next answer of any tool in the same conversation
carries one line for each card that got its answer since, "Approved
meanwhile: ...", and each card is told one time. ``get_approval_status``
gives such a line for each answered card, not for the newest one only. A
line goes only to the person who made the card, in the conversation where it
was made, and only in an answer that passed the consent gate.
"""
from __future__ import annotations

import asyncio
import json
import secrets

import pytest
from mcp import Client
from sqlalchemy import select, update

from erpclaw_core import administration, credentials, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, asgi_json, build_app, make_settings,
                                       meta, newest_card, tool_payload)
from test_books_server_route_consent import (_call, _route_meta, _sign_in_owner,
                                             _unmark, _waiting_token)

READ = ("get_metric", {"metric": "receivables"})


async def _card_waits(client, built, session: str, name: str):
    """One change call that answers that its card waits for the person; the stored card."""
    out = tool_payload(await client.call_tool("add_customer", {"name": name}, meta=meta(session)))
    assert out["kind"] == "card_waits" and out["waits_for"] == "you", out
    assert "meanwhile" not in out, out
    return newest_card(built, session)


async def _answer(built, card, word: str) -> dict:
    status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/{word}",
                                       {"version": card.version})
    assert status == 200, answered
    return answered


async def _read(client, session: str | None) -> dict:
    kwargs = {} if session is None else {"meta": meta(session)}
    return tool_payload(await client.call_tool(*READ, **kwargs))


def test_the_next_answer_of_any_tool_tells_a_yes_on_the_page_one_time(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            card = await _card_waits(client, built, "s-mw", "Meanwhile Customer")
            plain = await _read(client, "s-mw")
            assert "meanwhile" not in plain, plain

            answered = await _answer(built, card, "yes")
            assert answered["state"] == "posted"

            told = await _read(client, "s-mw")
            assert told["meanwhile"] == [
                "Approved meanwhile: Added Meanwhile Customer as a customer. owner approved the card."]
            assert {key: value for key, value in told.items() if key != "meanwhile"} == plain

            again = await _read(client, "s-mw")
            assert again == plain
            status = tool_payload(await client.call_tool("get_approval_status", {}, meta=meta("s-mw")))
            assert status["status"] == "answered" and "meanwhile" not in status, status

    asyncio.run(scenario())


def test_the_status_gives_the_answer_of_each_card_not_the_newest_only(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            first = await _card_waits(client, built, "s-two", "Early Customer")
            second = await _card_waits(client, built, "s-two", "Later Customer")
            assert (await _answer(built, first, "yes"))["state"] == "posted"
            assert (await _answer(built, second, "no"))["state"] == "declined"

            status = tool_payload(await client.call_tool("get_approval_status", {}, meta=meta("s-two")))
            assert status["status"] == "answered" and status["outcome"]["kind"] == "declined"
            assert status["meanwhile"] == [
                "Approved meanwhile: Added Early Customer as a customer. owner approved the card.",
                "Declined meanwhile: Add a customer (Name: Later Customer). Not saved. Nothing changed in your books.",
            ]
            later = tool_payload(await client.call_tool("get_approval_status", {}, meta=meta("s-two")))
            assert "meanwhile" not in later, later

    asyncio.run(scenario())


def test_a_change_asked_on_the_page_is_told_with_its_note(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            card = await _card_waits(client, built, "s-change", "Probe Customer")
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/change",
                                               {"note": "Use the name Probe Two"})
            assert status == 200 and answered["state"] == "change_asked", answered

            told = await _read(client, "s-change")
            assert told["meanwhile"] == [
                "Change asked meanwhile: Add a customer (Name: Probe Customer). Nothing was saved. "
                "The note: Use the name Probe Two"]
            assert "meanwhile" not in await _read(client, "s-change")

    asyncio.run(scenario())


def test_a_refused_approval_is_told_in_fixed_words(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            card = await _card_waits(client, built, "s-refused", "Refused Customer")
            with engine.begin() as conn:
                cid = conn.execute(select(m.company.c.id)).scalar_one()
                administration.revoke(conn, "owner", ["approve"], cid)
            answered = await _answer(built, card, "yes")
            assert answered["state"] == "refused" and answered["text"], answered

            told = await _read(client, "s-refused")
            assert told["meanwhile"] == [
                "Not saved meanwhile: Add a customer (Name: Refused Customer). "
                "The approval was refused. Nothing was saved."]
            assert answered["text"] not in json.dumps(told), told
            assert "meanwhile" not in await _read(client, "s-refused")

    asyncio.run(scenario())


def test_an_answer_withheld_by_the_key_check_leaves_the_line_for_the_next_answer(engine):
    sample = "sk_live_" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789")
                                  for _ in range(24))

    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            card = await _card_waits(client, built, "s-keys", "Keyed Customer")
            assert (await _answer(built, card, "yes"))["state"] == "posted"

            with engine.begin() as conn:
                conn.execute(update(m.party).where(m.party.c.name == "Acme Corporation")
                             .values(name=f"Acme Corporation {sample}"))
            withheld = await client.call_tool("list_customers", {}, meta=meta("s-keys"))
            assert tool_payload(withheld) == {"kind": "read", "text": credentials.WITHHELD}
            with engine.begin() as conn:
                conn.execute(update(m.party).where(m.party.c.name == f"Acme Corporation {sample}")
                             .values(name="Acme Corporation"))

            told = await _read(client, "s-keys")
            assert told["meanwhile"] == [
                "Approved meanwhile: Added Keyed Customer as a customer. owner approved the card."]
            assert "meanwhile" not in await _read(client, "s-keys")

    asyncio.run(scenario())


def test_another_conversation_never_hears_the_answer(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(), person_resolver=lambda ctx: owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            card = await _card_waits(client, built, "s-own", "Own Customer")
            assert (await _answer(built, card, "yes"))["state"] == "posted"

            for other in ("s-other", None):
                out = await _read(client, other)
                assert "meanwhile" not in out and "Own Customer" not in json.dumps(out), out
                status = tool_payload(await client.call_tool(
                    "get_approval_status", {}, **({} if other is None else {"meta": meta(other)})))
                assert "Own Customer" not in json.dumps(status), status

            own = await _read(client, "s-own")
            assert own["meanwhile"] == [
                "Approved meanwhile: Added Own Customer as a customer. owner approved the card."]

    asyncio.run(scenario())


def test_an_answer_that_the_consent_gate_stops_carries_no_line(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    _unmark(engine)

    async def scenario():
        owner = door.person(engine)
        built = build_app(engine, settings=make_settings(open_page=False),
                          person_resolver=lambda ctx: owner)
        cookies = await _sign_in_owner(engine, built.app)

        async def yes(token):
            status, _, payload = await _call(built.app, "GET", f"/api/cards/{token}", None, cookies)
            assert status == 200, payload.decode()
            shown = json.loads(payload.decode())
            status, _, payload = await _call(
                built.app, "POST", f"/api/cards/{token}/yes",
                {"csrf": cookies["erpclaw_csrf"], "version": shown["version"]}, cookies)
            assert status == 200 and json.loads(payload.decode())["state"] == "posted", payload.decode()

        given = _route_meta("s-gate", "anthropic/claude-sonnet-5-5")
        other = _route_meta("s-gate", "openrouter/qwen/qwen3.5-9b")
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(*READ, meta=given))
            assert out["kind"] == "card_waits" and out["action"] == "consent_hosted_model", out
            await yes(_waiting_token(built, "s-gate"))
            out = tool_payload(await client.call_tool(
                "add_customer", {"name": "Gate Customer"}, meta=given))
            assert out["kind"] == "card_waits" and out["action"] == "add_customer", out
            await yes(_waiting_token(built, "s-gate"))

            stopped = tool_payload(await client.call_tool(*READ, meta=other))
            assert stopped["kind"] == "card_waits" and stopped["action"] == "consent_hosted_model"
            assert "meanwhile" not in stopped and "Gate Customer" not in json.dumps(stopped), stopped

            told = tool_payload(await client.call_tool(*READ, meta=given))
            assert told["kind"] == "read", told
            assert told["meanwhile"] == [
                "Approved meanwhile: Added Gate Customer as a customer. owner approved the card."]

    asyncio.run(scenario())


def _clerk(engine) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
    return door.person(engine, "clerk")


class Who:
    """The person of the next call: one server, several persons."""

    def __init__(self, person: dict):
        self.person = person

    def __call__(self, ctx) -> dict:
        return self.person


@pytest.mark.postgres_only("roles and grants")
def test_the_clerk_hears_the_yes_of_another_person_and_the_approver_does_not(engine):
    async def scenario():
        owner = door.person(engine)
        clerk = _clerk(engine)
        who = Who(clerk)
        built = build_app(engine, settings=make_settings(), person_resolver=who)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool("create_invoice", dict(INVOICE),
                                                      meta=meta("s-shared")))
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person", out
            card = newest_card(built, "s-shared")
            answered = await _answer(built, card, "yes")
            assert answered["state"] == "posted"

            who.person = owner
            mine = await _read(client, "s-shared")
            assert "meanwhile" not in mine and "INV-" not in json.dumps(mine), mine

            who.person = clerk
            told = await _read(client, "s-shared")
            text = card.outcome["text"]
            assert "INV-" in text, text
            assert told["meanwhile"] == [f"Approved meanwhile: {text}"]
            assert "meanwhile" not in await _read(client, "s-shared")

    asyncio.run(scenario())
