"""What the model hears and gets back from the books server.

The handshake text is made for each connection. A kept call result counts
only for the same call: the same number, name and fields. The status tool
lists the last ten cards of the person who asks.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import timedelta

import pytest

from conftest import drop_everything, empty_books
from mcp import Client
from mcp.types import CallToolResult
from sqlalchemy import select

from erpclaw_books_server import text
from erpclaw_books_server.cards import utcnow
from erpclaw_core import administration, db, door, models as m, setup
from test_books_server_helpers import (INVOICE, Elicitation, asgi_json, build_open,
                                       meta, newest_card, tool_payload, wait_for)

SETUP_FIELDS = {"name": "Stark Manufacturing", "currency": "USD",
                "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"}


async def _raw_call(client: Client, name: str, arguments: dict,
                    session_id: str, request_id: str, envelope: dict | None = None) -> dict:
    """One tools/call under an explicit JSON-RPC request id (a program that
    counts its numbers again sends the same one for another question)."""
    params = {"name": name, "arguments": arguments,
              "_meta": {"ai.opencode/sessionID": session_id, **(envelope or {})}}
    raw = await client.session._dispatcher.send_raw_request(
        "tools/call", params, {"request_id": request_id})
    return tool_payload(CallToolResult.model_validate(raw))


def test_a_chat_that_connects_after_the_set_up_hears_the_set_up_books():
    async def scenario(eng):
        owner = door.person(eng)
        built = build_open(eng, owner, loader=False)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy") as before:
            assert before.instructions == text.NOT_SET_UP
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "set_up_company", dict(SETUP_FIELDS), meta=meta("s-setup")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-setup")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            await asyncio.wait_for(task, 15)
        async with Client(built.mcp_server, mode="legacy") as after:
            heard = after.instructions
        assert text.NOT_SET_UP not in heard
        assert heard.startswith("Books of Stark Manufacturing. Currency: USD.")
        assert built.mcp_server.instructions == heard

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        asyncio.run(scenario(eng))
    finally:
        drop_everything(eng)
        eng.dispose()


def test_the_same_number_with_other_fields_is_a_new_call(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            first = await _raw_call(client, "get_metric", {"metric": "receivables"},
                                    "s-count", "1")
            other = await _raw_call(client, "get_metric", {"metric": "payables"},
                                    "s-count", "1")
            assert first["kind"] == "read" and other["kind"] == "read"
            assert other != first, "the answer to the first question came back"
            again = await _raw_call(client, "get_metric", {"metric": "receivables"},
                                    "s-count", "1")
            assert again == first
            # another tool under the same number is a new call too
            named = await _raw_call(client, "get_approval_status", {}, "s-count", "1")
            assert named["kind"] == "card_status"

    asyncio.run(scenario())


def test_the_same_number_with_the_same_fields_gives_the_first_answer_and_no_second_card(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        other_fields = {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": "3"}]}
        async with Client(built.mcp_server, mode="legacy") as client:
            first = await _raw_call(client, "create_invoice", dict(INVOICE), "s-same", "7")
            assert first["kind"] == "card_waits" and len(built.store._cards) == 1
            again = await _raw_call(client, "create_invoice", dict(INVOICE), "s-same", "7")
            assert again == first
            assert len(built.store._cards) == 1, "the repeated call made a second card"
            new = await _raw_call(client, "create_invoice", other_fields, "s-same", "7")
            assert new["kind"] == "card_waits"
            assert len(built.store._cards) == 2, "the new fields were not a new call"

    asyncio.run(scenario())


def test_the_status_tool_lists_the_last_ten_cards_of_the_person(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            async def status():
                return tool_payload(await client.call_tool(
                    "get_approval_status", {}, meta=meta("s-list")))

            async def prepare(quantity: str):
                return tool_payload(await client.call_tool(
                    "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": quantity}]},
                    meta=meta("s-list")))

            await prepare("2")
            one = await status()
            assert one == {"kind": "card_status", "status": "waits", "waits_for": "you"}

            card = newest_card(built, "s-list")
            code, answered = await asgi_json(built.app, "POST",
                                             f"/api/cards/{card.page_token}/yes",
                                             {"version": card.version})
            assert code == 200 and answered["state"] == "posted"
            for number in range(3, 14):
                await prepare(str(number))
            assert len(built.store._cards) == 12
            listed = await status()
            assert listed["status"] == "waits"
            lines = listed["cards"]
            assert len(lines) == 10
            assert [line["state"] for line in lines][0] == "waiting"
            assert all(line["action"] == "create_invoice" and line["title"] for line in lines)
            assert [line["state"] for line in lines[1:]] == ["waiting"] * 9
            blob = json.dumps(listed)
            for held in (card.card_id, card.digest, card.page_token):
                assert held not in blob

    asyncio.run(scenario())


def test_the_status_list_names_an_approved_card(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-two"))
            card = newest_card(built, "s-two")
            code, answered = await asgi_json(built.app, "POST",
                                             f"/api/cards/{card.page_token}/yes",
                                             {"version": card.version})
            assert code == 200 and answered["state"] == "posted"
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-two"))
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-two")))
            assert listed["status"] == "waits"
            assert [(line["action"], line["state"]) for line in listed["cards"]] == [
                ("add_customer", "waiting"), ("create_invoice", "approved")]

    asyncio.run(scenario())


def test_the_status_list_names_a_declined_card_and_one_that_is_out_of_date(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-old"))
            old = newest_card(built, "s-old")
            old.expires_at = utcnow() - timedelta(seconds=1)
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-old"))
            card = newest_card(built, "s-old")
            assert card is not old
            code, answered = await asgi_json(built.app, "POST",
                                             f"/api/cards/{card.page_token}/no",
                                             {"version": card.version})
            assert code == 200 and answered["state"] == "declined"
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-old")))
            assert listed["status"] == "answered"
            assert [(line["action"], line["state"]) for line in listed["cards"]] == [
                ("create_invoice", "declined"), ("add_customer", "out of date")]

    asyncio.run(scenario())


def test_the_same_number_and_fields_on_a_new_connection_is_a_new_call(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as first_connection:
            first = await _raw_call(first_connection, "create_invoice", dict(INVOICE), "s-conn", "5")
            assert first["kind"] == "card_waits" and len(built.store._cards) == 1
            again = await _raw_call(first_connection, "create_invoice", dict(INVOICE), "s-conn", "5")
            assert again == first and len(built.store._cards) == 1
        # the program connects again in the same conversation and counts from the start
        async with Client(built.mcp_server, mode="legacy") as second_connection:
            second = await _raw_call(second_connection, "create_invoice", dict(INVOICE), "s-conn", "5")
            assert second["kind"] == "card_waits"
            assert len(built.store._cards) == 2, "the answer of the older connection came back"

    asyncio.run(scenario())


def test_an_older_card_that_a_newer_card_ended_is_out_of_date(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        # a client that shows links: its cards do not wait on the page, so a
        # newer card of the conversation ends the older one in the books
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=Elicitation("accept")) as client:
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-ended"))
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-ended"))
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-ended")))
            newer, older = listed["cards"]
            assert (newer["action"], newer["state"], newer["waits_for"]) == (
                "create_invoice", "waiting", "you")
            assert older["action"] == "add_customer" and older["state"] == "out of date"
            assert "waits_for" not in older

    asyncio.run(scenario())


def test_a_card_answered_long_ago_or_before_a_restart_still_shows_as_approved(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-late"))
            card = newest_card(built, "s-late")
            code, answered = await asgi_json(built.app, "POST",
                                             f"/api/cards/{card.page_token}/yes",
                                             {"version": card.version})
            assert code == 200 and answered["state"] == "posted"
            card.answered_at = utcnow() - timedelta(minutes=61)
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-late"))
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-late")))
            assert card.page_token not in built.store._cards, "the store still holds the old card"
            assert [(line["action"], line["state"]) for line in listed["cards"]] == [
                ("add_customer", "waiting"), ("create_invoice", "approved")]
            # a restart empties the store; the books still know both cards
            built.store._cards.clear()
            after = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-late")))
            assert after["status"] == "none"
            assert [(line["action"], line["state"], line.get("waits_for")) for line in after["cards"]] == [
                ("add_customer", "waiting", "you"), ("create_invoice", "approved", None)]

    asyncio.run(scenario())


def test_each_line_names_what_tells_the_cards_apart_from_the_books_card(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            for quantity in ("2", "3"):
                await client.call_tool(
                    "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": quantity}]},
                    meta=meta("s-about"))
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-about")))
            newer, older = listed["cards"]
            # the model sent a quantity; the line says what the books card says
            assert newer["about"] == "Customer: Acme Corporation, Total: 84.00 USD"
            assert older["about"] == "Customer: Acme Corporation, Total: 56.00 USD"
            assert "quantity" not in json.dumps(listed)

    asyncio.run(scenario())


def test_a_refused_card_is_named_refused(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-refuse")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-refuse")
            with engine.begin() as conn:
                company = conn.execute(select(m.company.c.id)).scalar_one()
                administration.revoke(conn, "owner", ["approve"], company)
            code, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                             {"version": card.version})
            assert code == 200 and answered["state"] == "refused"
            await asyncio.wait_for(task, 15)
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-refuse"))
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-refuse")))
            assert [(line["action"], line["state"]) for line in listed["cards"]] == [
                ("add_customer", "waiting"), ("create_invoice", "refused")]

    asyncio.run(scenario())


def test_a_posting_refused_at_the_commit_stays_refused_after_the_store_forgets_it(engine, monkeypatch):
    from erpclaw_core import party_contracts
    from erpclaw_core.common import Refusal

    def refuse(*args, **kwargs):
        raise Refusal("The customer could not be saved.", "invalid_field")

    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-late-refuse"))
            card = newest_card(built, "s-late-refuse")
            monkeypatch.setattr(party_contracts, "create_party", refuse)
            code, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                             {"version": card.version})
            assert code == 200 and answered["state"] == "refused"
            with engine.connect() as conn:
                assert conn.execute(select(m.operation_outcome.c.status)).scalar_one() == "refused"
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-late-refuse"))
            first = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-late-refuse")))
            assert [(line["action"], line["state"]) for line in first["cards"]] == [
                ("create_invoice", "waiting"), ("add_customer", "refused")]
            # the store forgets the answer (an hour, or a restart): the books still say refused
            built.store._cards.clear()
            after = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-late-refuse")))
            assert [(line["action"], line["state"]) for line in after["cards"]] == [
                ("create_invoice", "waiting"), ("add_customer", "refused")]

    asyncio.run(scenario())


def test_a_connection_with_no_transport_session_keeps_the_key_of_the_call(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        # the newer protocol: no handshake, no session id, a connection for each request
        envelope = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientCapabilities": {}}
        async with Client(built.mcp_server, mode="2026-07-28") as client:
            first = await _raw_call(client, "create_invoice", dict(INVOICE), "s-modern", "9", envelope)
            assert first["kind"] == "card_waits" and len(built.store._cards) == 1
            again = await _raw_call(client, "create_invoice", dict(INVOICE), "s-modern", "9", envelope)
            assert again == first
            assert len(built.store._cards) == 1, "the repeated call made a second card"
            new = await _raw_call(client, "create_invoice",
                                  {"customer": "Acme Corporation",
                                   "items": [{"item": "Copper Wire", "quantity": "3"}]},
                                  "s-modern", "9", envelope)
            assert new["kind"] == "card_waits" and len(built.store._cards) == 2

    asyncio.run(scenario())


@pytest.mark.postgres_only("a second person: the single-person edition has one")
def test_two_persons_with_no_session_id_each_see_only_their_own_cards(engine):
    async def scenario():
        owner = door.person(engine)
        with engine.begin() as conn:
            company = conn.execute(select(m.company.c.id)).scalar_one()
            administration.add_principal(conn, "Priya", ["view", "draft"], [company])
        priya = door.person(engine, "Priya")
        as_owner = build_open(engine, owner, link_request="off")
        as_priya = build_open(engine, priya, link_request="off")
        async with Client(as_owner.mcp_server, mode="legacy") as one, \
                Client(as_priya.mcp_server, mode="legacy") as two:
            for name in ("Owner One", "Owner Two"):
                await one.call_tool("add_customer", {"name": name})
            for name in ("Priya One", "Priya Two", "Priya Three"):
                await two.call_tool("add_customer", {"name": name})
            mine = tool_payload(await one.call_tool("get_approval_status", {}))
            hers = tool_payload(await two.call_tool("get_approval_status", {}))
            assert len(mine["cards"]) == 2, mine
            assert len(hers["cards"]) == 3, hers

    asyncio.run(scenario())


def test_a_card_that_asked_for_a_change_or_was_stopped_is_declined(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), link_request="off")
        async with Client(built.mcp_server, mode="legacy") as client:
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-words"))
            card = newest_card(built, "s-words")
            code, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/change",
                                             {"note": "Make it three coils"})
            assert code == 200 and answered["state"] == "change_asked"
            assert card.state == "change_asked"
            await client.call_tool("add_customer", {"name": "Zed Traders"}, meta=meta("s-words"))
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-words")))
            assert [(line["action"], line["state"]) for line in listed["cards"]] == [
                ("add_customer", "waiting"), ("create_invoice", "declined")]
        stopper = Elicitation("accept")
        showing = build_open(engine, door.person(engine))
        async with Client(showing.mcp_server, mode="legacy", elicitation_callback=stopper) as client:
            task = asyncio.ensure_future(client.call_tool(
                "add_customer", {"name": "Stopped Customer"}, meta=meta("s-stop")))
            await wait_for(lambda: stopper.requests)
            await asyncio.sleep(0.2)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await wait_for(lambda: newest_card(showing, "s-stop").state != "waits")
            assert newest_card(showing, "s-stop").state == "stopped"
            more = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-stop")))
            # one card of this conversation: the status holds the stopped card as it did
            assert more["status"] == "answered" and "cards" not in more
            one_more = asyncio.ensure_future(client.call_tool(
                "create_invoice", dict(INVOICE), meta=meta("s-stop")))
            await wait_for(lambda: len(stopper.requests) == 2)
            listed = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-stop")))
            assert [(line["action"], line["state"]) for line in listed["cards"]] == [
                ("create_invoice", "waiting"), ("add_customer", "declined")]
            one_more.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await one_more

    asyncio.run(scenario())
