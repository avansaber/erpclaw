"""The tool call answers within its limit for the hanging steps.

Played the way the tool-server tests play them: the tool call returns at
once for a card another person must approve, for the step after set-up,
and for the tool calls of a hanging step. The chat turns hung in the
runner's waits, never here.
"""
from __future__ import annotations

import asyncio
import json

from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from mcp import Client
from sqlalchemy import select

from erpclaw_core import administration, db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from test_books_server_helpers import (Elicitation, asgi_json, build_open,
                                       meta, newest_card, tool_payload,
                                       wait_for)
import pytest

LIMIT = 10.0

SETUP_FIELDS = {"name": "Loomline Tees", "currency": "USD",
                "fiscal_year_start_month": 1, "date_order": "MDY",
                "time_zone": "UTC"}

OPENING_FIELDS = {"bank_lines": [{"amount": "4200.00"}],
                  "customer_lines": [{"customer": "Acme Corporation",
                                      "amount": "600.00"}]}

PRIYA_INVOICE = {"customer": "Initech",
                 "items": [{"item": "Motor Housing Unit", "quantity": "3",
                            "rate": "120.00"}]}


def _bookkeeper(engine, name="Priya"):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        if IS_SQLITE_RUN:  # file books refuse a second person at creation; seed the row as setup
            from erpclaw_core.common import new_id, now

            pid = new_id()
            conn.execute(m.principal.insert().values(
                id=pid, name=name, kind="person", disabled=False, grants_version=1,
                token_sha256=None, created_at=now()))
            for perm in ("view", "draft"):
                conn.execute(m.principal_grant.insert().values(
                    principal_id=pid, company_id=cid, permission=perm))
        else:
            administration.add_principal(conn, name, ["view", "draft"], [cid])
    return door.person(engine, name)


def test_another_person_card_returns_at_once(engine):
    """Priya may prepare but not approve. The tool call
    returns card_waits at once, with no link request, even when the chat
    side can show a link."""

    async def scenario():
        priya = _bookkeeper(engine)
        built = build_open(engine, priya)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            out = tool_payload(await asyncio.wait_for(client.call_tool(
                "create_invoice", dict(PRIYA_INVOICE),
                meta=meta("s-priya")), LIMIT))
            assert out == {"kind": "card_waits", "action": "create_invoice",
                           "waits_for": "another person",
                           "text": "The card is ready. "
                                   "It waits for a person who may approve it."}
            assert elicit.requests == []
            status = tool_payload(await asyncio.wait_for(client.call_tool(
                "get_approval_status", {}, meta=meta("s-priya")), LIMIT))
            assert status == {"kind": "card_status", "status": "waits",
                              "waits_for": "another person"}

    asyncio.run(scenario())


def test_step_after_setup_returns_at_once():
    """After set_up_company posted, the opening-position
    tool call answers at once through the tool server."""

    async def scenario(eng):
        owner = door.person(eng)
        built = build_open(eng, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "set_up_company", dict(SETUP_FIELDS), meta=meta("s-setup")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-setup")
            assert card is not None
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/yes",
                {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            await client.list_tools()
            posted = tool_payload(await asyncio.wait_for(task, LIMIT))
            assert posted["kind"] == "posted"
        async with Client(built.mcp_server, mode="legacy") as plain:
            out = tool_payload(await asyncio.wait_for(plain.call_tool(
                "record_opening_position", json.loads(
                    json.dumps(OPENING_FIELDS)),
                meta=meta("s-opening")), LIMIT))
            assert out["kind"] == "card_waits"
            assert out["waits_for"] == "you"
            assert out["link"].startswith("http://127.0.0.1:8001/a/")

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        asyncio.run(scenario(eng))
    finally:
        drop_everything(eng)
        eng.dispose()


def test_reply_step_tool_calls_return_at_once(engine):
    """Whatever the model calls on the way to its
    question answers at once: a refusal for the missing customer, a read
    for a list, and the link request for a card arrives at once too."""

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as plain:
            out = tool_payload(await asyncio.wait_for(plain.call_tool(
                "create_invoice", {"items": [{"item": "Projectors",
                                              "quantity": "6",
                                              "rate": "780.00"}]},
                meta=meta("s-tax")), LIMIT))
            assert out["kind"] == "refusal"
            out = tool_payload(await asyncio.wait_for(plain.call_tool(
                "get_metric", {"metric": "receivables"},
                meta=meta("s-tax")), LIMIT))
            assert out["kind"] == "read"
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit) as client:
            task = asyncio.ensure_future(client.call_tool(
                "add_item", {"name": "Projectors", "price": "780.00"},
                meta=meta("s-tax-card")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-tax-card")
            assert card is not None
            status, answered = await asgi_json(
                built.app, "POST", f"/api/cards/{card.page_token}/no")
            assert status == 200 and answered["state"] == "declined"
            out = tool_payload(await asyncio.wait_for(task, LIMIT))
            assert out["kind"] == "declined"

    asyncio.run(scenario())
