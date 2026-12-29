"""One card, read by the waiting list while the chat's call is storing it.

The door makes the card in a worker thread, and the call stores it on the
event loop after that. A read of the waiting list in between already finds
the card in the books. The card must still be one card for the server: the
chat's link and the waiting list's link answer the same card. A Yes on both
links posts once (one posting in the ledger, the amounts once) and the chat's
call hears "posted"; a No on one link ends the card on both, and the chat's
call hears "declined" at once instead of waiting until the card is too old.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

import anyio.from_thread
from mcp import Client

from erpclaw_core import door
from test_books_server_helpers import (Elicitation, asgi_json, build_open, meta,
                                       new_ledger_lines, picture, pictures,
                                       tool_payload, wait_for)

INVOICE_TOOL = "create_invoice"
INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _read_list_after_card_made(monkeypatch, built, seen: list):
    """Read the waiting list in the gap between the door's card and the store."""
    real_act = door.act

    def act(engine, name, *args, **kwargs):
        result = real_act(engine, name, *args, **kwargs)
        if name == INVOICE_TOOL and isinstance(result, dict) and result.get("kind") == "card" and not seen:
            seen.append(anyio.from_thread.run(asgi_json, built.app, "GET", "/api/waiting"))
        return result

    monkeypatch.setattr(door, "act", act)


def _links(listed) -> list[str]:
    status, data = listed
    assert status == 200, data
    return [entry["link"] for entry in data["mine"] + data["others"]]


def test_yes_on_both_links_posts_once_and_the_chat_hears_posted(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        seen: list = []
        _read_list_after_card_made(monkeypatch, built, seen)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
                call = asyncio.ensure_future(client.call_tool(INVOICE_TOOL, dict(INVOICE), meta=meta("s-gap-yes")))
                await wait_for(lambda: elicit.requests)
                chat_link = "/a/" + elicit.requests[0].url.rsplit("/a/", 1)[1]
                assert len(seen) == 1
                listed = _links(seen[0])
                assert len(listed) == 1
                list_link = listed[0]
                assert list_link == chat_link
                # The waiting list's link first, then the chat's link.
                answers = []
                for link in (list_link, chat_link):
                    token = link[len("/a/"):]
                    status, shown = await asgi_json(built.app, "GET", f"/api/cards/{token}")
                    assert status == 200, shown
                    answers.append(await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": shown["version"]}))
                out = tool_payload(await asyncio.wait_for(call, 15))
            after = picture(pic)
        assert answers[0][0] == 200 and answers[0][1]["state"] == "posted"
        assert answers[1][1].get("state") != "refused", answers[1]
        assert out["kind"] == "posted" and out["action"] == INVOICE_TOOL, out
        lines = new_ledger_lines(before, after)
        postings = {row["posting_id"] for key, row in after["ledger_entry"].items()
                    if key not in before["ledger_entry"]}
        assert len(postings) == 1
        debit = sum((Decimal(line["amount"]) for line in lines if line["side"] == "debit"), Decimal("0"))
        credit = sum((Decimal(line["amount"]) for line in lines if line["side"] == "credit"), Decimal("0"))
        assert debit == credit == Decimal(answers[0][1]["data"]["total"])
        assert len(after["sales_invoice"]) == len(before["sales_invoice"]) + 1

    asyncio.run(scenario())


def test_no_on_the_list_link_ends_the_card_for_the_chat_too(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        seen: list = []
        _read_list_after_card_made(monkeypatch, built, seen)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
                call = asyncio.ensure_future(client.call_tool(INVOICE_TOOL, dict(INVOICE), meta=meta("s-gap-no")))
                await wait_for(lambda: elicit.requests)
                chat_token = elicit.requests[0].url.rsplit("/a/", 1)[1]
                listed = _links(seen[0])
                assert len(listed) == 1
                list_token = listed[0][len("/a/"):]
                assert list_token == chat_token
                status, shown = await asgi_json(built.app, "GET", f"/api/cards/{list_token}")
                assert status == 200, shown
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{list_token}/no",
                                                   {"version": shown["version"]})
                assert status == 200 and answered["state"] == "declined", answered
                out = tool_payload(await asyncio.wait_for(call, 15))
                status, chat_card = await asgi_json(built.app, "GET", f"/api/cards/{chat_token}")
                assert status == 200 and chat_card["state"] == "declined", chat_card
                status, listed_now = await asgi_json(built.app, "GET", "/api/waiting")
                assert status == 200 and listed_now["mine"] == [] and listed_now["others"] == []
            after = picture(pic)
        assert out["kind"] == "declined" and out["action"] == INVOICE_TOOL, out
        assert new_ledger_lines(before, after) == []
        assert len(after["sales_invoice"]) == len(before["sales_invoice"])

    asyncio.run(scenario())
