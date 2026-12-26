"""A status answer that holds a key is withheld, and still says what became of the card.

The sample key is made at run time from its prefix and random characters, so no key-shaped value is written in a
file.
"""
from __future__ import annotations

import asyncio
import json
import secrets

import pytest
from sqlalchemy import select

from mcp import Client

from erpclaw_books_server import cards, tools
from erpclaw_core import credentials, door
from erpclaw_core import models as m
from test_books_server_helpers import Elicitation, asgi_json, build_open, meta, newest_card, tool_payload, wait_for
from test_books_server_repeat import _raw_call

ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789"


def _sample() -> str:
    return "sk_live_" + "".join(secrets.choice(ALNUM) for _ in range(24))


def _status(outcome) -> dict:
    """The reply in place of a status answer that holds an old name shaped like a key."""
    answer = cards.status_result("answered", outcome=outcome)
    reply = tools.withheld_result(tools.ok_result(answer))
    assert not reply.is_error
    return json.loads(reply.content[0].text)


@pytest.mark.parametrize("kind,words", [
    ("posted", "The change was saved. Do not make it again."),
    ("declined", "The change was declined."),
    ("change_asked", "The person asked for a change."),
    ("too_old", "The card was too old."),
    ("refusal", "The change was refused and not saved."),
])
def test_a_withheld_status_answer_says_what_became_of_the_card(kind, words):
    sample = _sample()
    reply = _status({"kind": kind, "action": "add_customer", "text": f"Legacy {sample}"})
    assert reply == {"kind": kind, "text": f"{words} {credentials.WITHHELD}"}
    assert sample[8:] not in json.dumps(reply)


@pytest.mark.parametrize("outcome", [
    None,
    {"kind": "old words", "text": "old words"},
    "posted",
])
def test_a_withheld_status_answer_with_no_listed_outcome_is_a_withheld_read(outcome):
    assert _status(outcome) == {"kind": "read", "text": credentials.WITHHELD}


def test_a_withheld_direct_refusal_says_the_change_was_not_saved():
    sample = _sample()
    held = tools.ok_result({"kind": "refusal", "action": "add_customer", "code": "unknown", "text": f"Legacy {sample}"})
    reply = json.loads(tools.withheld_result(held).content[0].text)
    assert reply == {"kind": "refusal", "text": f"The change was refused and not saved. {credentials.WITHHELD}"}
    assert sample[8:] not in json.dumps(reply)


def test_the_status_of_a_saved_change_with_a_key_in_it_says_it_was_saved(engine, monkeypatch):
    sample = _sample()
    owner = door.person(engine)
    session_id = "s-status"
    saved = {"kind": "posted", "text": f"The change was saved. Do not make it again. {credentials.WITHHELD}"}
    built_reply = cards.posted_result

    def reply_with_an_old_name(action, text, data, **more):
        return built_reply(action, f"{text} Legacy {sample}", data, **more)

    monkeypatch.setattr(cards, "posted_result", reply_with_an_old_name)

    async def scenario():
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            first = asyncio.create_task(_raw_call(client, "add_customer", {"name": "Status Customer"},
                                                  session_id, "save"))
            try:
                await wait_for(lambda: elicit.requests)
                card = newest_card(built, session_id)
                status, answer = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                                 {"version": card.version})
                assert status == 200 and answer["state"] == "posted", answer
                await asyncio.wait_for(first, 15)
            finally:
                if not first.done():
                    first.cancel()
                    await asyncio.gather(first, return_exceptions=True)
            asked = await client.call_tool("get_approval_status", {}, meta=meta(session_id))
            assert tool_payload(asked) == saved

    asyncio.run(scenario())
    with engine.connect() as conn:
        names = conn.execute(select(m.party.c.name)).scalars().all()
    assert names.count("Status Customer") == 1
