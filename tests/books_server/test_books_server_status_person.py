"""get_approval_status answers only for the cards of the person who asks.

The status tool gives the newest card of the person who asks, in that
conversation. With no session id the conversation is the person's own: one
person never gets the waiting state or the posted result of another
person's card. Two persons who send the same session id each see only
their own cards.
"""
from __future__ import annotations

import asyncio
import json

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server import cards as cards_mod
from erpclaw_books_server.app import build_app
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, Elicitation, approval_status,
                                       asgi_json, latest_approval, make_settings,
                                       meta, pictures, tool_payload)
import pytest

NONE = {"kind": "card_status", "status": "none"}
WAITS_ANOTHER = {"kind": "card_status", "status": "waits", "waits_for": "another person"}


def _clerk(engine) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
    return door.person(engine, "clerk")


def _approver(engine, name: str) -> dict:
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, ["view", "draft", "approve", "post"], [cid])
    return door.person(engine, name)


class Who:
    """The person of the next call: one server, several persons."""

    def __init__(self, person: dict):
        self.person = person

    def __call__(self, ctx) -> dict:
        return self.person


def _build(engine, who: Who):
    return build_app(engine, settings=make_settings(), person_resolver=who)


def _card_of(built, person: dict) -> cards_mod.Card:
    found = [card for card in built.store._cards.values()
             if card.preparer.get("id") == person["id"]]
    assert len(found) == 1
    return found[0]


async def _status(client, session_id: str | None) -> dict:
    kwargs = {} if session_id is None else {"meta": meta(session_id)}
    return tool_payload(await client.call_tool("get_approval_status", {}, **kwargs))


@pytest.mark.postgres_only("roles and grants")
def test_with_no_session_id_the_owner_never_sees_the_clerks_card(engine):
    async def scenario():
        owner = door.person(engine)
        clerk = _clerk(engine)
        who = Who(clerk)
        built = _build(engine, who)
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=Elicitation("accept")) as client:
            out = tool_payload(await client.call_tool("create_invoice", dict(INVOICE)))
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person"
            assert await _status(client, None) == WAITS_ANOTHER

            who.person = owner
            assert await _status(client, None) == NONE

            card = _card_of(built, clerk)
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"

            mine = await _status(client, None)
            assert mine == NONE
            assert "INV-" not in json.dumps(mine)

            who.person = clerk
            theirs = await _status(client, None)
            assert theirs["status"] == "answered"
            assert theirs["outcome"]["kind"] == "posted"
            assert theirs["outcome"]["action"] == "create_invoice"

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_two_persons_with_one_session_id_see_only_their_own_cards(engine):
    async def scenario():
        owner = door.person(engine)
        clerk = _clerk(engine)
        who = Who(clerk)
        built = _build(engine, who)
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=Elicitation("accept")) as client:
            out = tool_payload(await client.call_tool("create_invoice", dict(INVOICE),
                                                      meta=meta("s-shared")))
            assert out["kind"] == "card_waits" and out["waits_for"] == "another person"

            who.person = owner
            assert await _status(client, "s-shared") == NONE

            who.person = clerk
            assert await _status(client, "s-shared") == WAITS_ANOTHER
            assert await _status(client, "s-other") == NONE
            assert await _status(client, None) == NONE

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_a_second_person_in_one_session_does_not_end_the_first_persons_card(engine):
    async def scenario():
        clerk = _clerk(engine)
        mo = _approver(engine, "Mo")
        who = Who(clerk)
        built = _build(engine, who)
        with pictures() as pic:
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=Elicitation("accept")) as client:
                out = tool_payload(await client.call_tool("create_invoice", dict(INVOICE),
                                                          meta=meta("s-shared")))
                assert out["kind"] == "card_waits"
                clerk_card_id, _digest = latest_approval(pic)

                who.person = mo
                mine = asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Shared Session Customer"}, meta=meta("s-shared")))
                try:
                    async def mo_card_stored():
                        while not any(card.preparer.get("id") == mo["id"]
                                      for card in built.store._cards.values()):
                            await asyncio.sleep(0.02)
                    await asyncio.wait_for(mo_card_stored(), 10)
                    assert approval_status(pic, clerk_card_id) == "pending"

                    who.person = clerk
                    assert await _status(client, "s-shared") == WAITS_ANOTHER
                finally:
                    mine.cancel()
                    try:
                        await mine
                    except BaseException:
                        pass

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_a_second_person_in_one_session_does_not_wait_for_the_first_persons_card(engine):
    async def scenario():
        ana = _approver(engine, "Ana")
        mo = _approver(engine, "Mo")
        who = Who(ana)
        built = _build(engine, who)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            calls = [asyncio.ensure_future(client.call_tool(
                "add_customer", {"name": "Ana Customer"}, meta=meta("s-shared")))]
            try:
                await asyncio.wait_for(_until(lambda: len(elicit.requests) == 1), 10)
                who.person = mo
                calls.append(asyncio.ensure_future(client.call_tool(
                    "add_customer", {"name": "Mo Customer"}, meta=meta("s-shared"))))
                await asyncio.wait_for(_until(lambda: len(elicit.requests) == 2), 10)
                assert not calls[0].done() and not calls[1].done()
                assert await _status(client, "s-shared") == {
                    "kind": "card_status", "status": "waits", "waits_for": "you"}
                assert _card_of(built, ana).state == cards_mod.WAITS
                assert _card_of(built, mo).state == cards_mod.WAITS
            finally:
                for call in calls:
                    call.cancel()
                    try:
                        await call
                    except BaseException:
                        pass

    asyncio.run(scenario())


async def _until(predicate):
    while not predicate():
        await asyncio.sleep(0.02)
