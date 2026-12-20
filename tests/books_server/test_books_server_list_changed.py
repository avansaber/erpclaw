"""The server tells the chat program when the tool list changes, and waits for the new list."""
from __future__ import annotations

import asyncio
import time

from conftest import drop_everything, empty_books
from mcp import Client
from sqlalchemy import select, update

from erpclaw_books_server.app import build_app
from erpclaw_core import administration, db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from test_books_server_helpers import (Elicitation, Notes, asgi_json,
                                       build_open, make_settings, meta,
                                       newest_card, tool_payload, wait_for)
import pytest

SETUP_FIELDS = {"name": "Stark Manufacturing", "currency": "USD",
                "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"}
LIST_CHANGED = "notifications/tools/list_changed"


def _list_changed(notes: Notes) -> list:
    return [item for item in notes.items if getattr(item, "method", "") == LIST_CHANGED]


def test_server_declares_tools_can_change(engine):
    owner = door.person(engine)
    built = build_open(engine, owner)
    options = built.mcp_server.create_initialization_options()
    assert options.capabilities.tools is not None
    assert options.capabilities.tools.list_changed is True


def test_switch_on_plugin_notifies_and_waits_for_relist(engine):
    async def scenario():
        with engine.begin() as conn:
            done = conn.execute(update(m.plugin_install).where(
                m.plugin_install.c.name == "exchange_rates").values(status="disabled"))
            assert done.rowcount == 1
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            before = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" not in before
            assert "switch_on_plugin" in before
            task = asyncio.ensure_future(client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-switch")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-switch")
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "posted" and out["action"] == "switch_on_plugin"
            assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_result_returns_without_relist_after_two_seconds(engine):
    async def scenario():
        with engine.begin() as conn:
            done = conn.execute(update(m.plugin_install).where(
                m.plugin_install.c.name == "exchange_rates").values(status="disabled"))
            assert done.rowcount == 1
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            await client.list_tools()
            task = asyncio.ensure_future(client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-timeout")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-timeout")
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            await wait_for(lambda: _list_changed(notes))
            started = time.monotonic()
            out = tool_payload(await asyncio.wait_for(task, 15))
            waited = time.monotonic() - started
            assert out["kind"] == "posted"
            assert 1.9 <= waited < 10, waited

    asyncio.run(scenario())


def test_set_up_company_notifies_and_new_list():
    async def scenario(eng):
        owner = door.person(eng)
        built = build_open(eng, owner)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            before = {tool.name for tool in (await client.list_tools()).tools}
            assert before == {"set_up_company", "get_approval_status"}
            task = asyncio.ensure_future(client.call_tool(
                "set_up_company", dict(SETUP_FIELDS), meta=meta("s-setup")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-setup")
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "record_opening_position" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "posted" and out["action"] == "set_up_company"

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        asyncio.run(scenario(eng))
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_rights_change_notifies_before_next_result(engine):
    async def scenario():
        with engine.begin() as conn:
            company_id = conn.execute(select(m.company.c.id)).scalar_one()
            administration.add_principal(conn, "ana", ["view"], [company_id])
        built = build_app(engine, settings=make_settings(),
                          person_resolver=lambda ctx: door.person(engine, "ana"))
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            before = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_metric" in before
            assert "create_invoice" not in before
            with engine.begin() as conn:
                company_id = conn.execute(select(m.company.c.id)).scalar_one()
                administration.grant(conn, "ana", ["draft"], company_id)
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-rights")))
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "create_invoice" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "read" and out["action"] == "get_metric"

    asyncio.run(scenario())


def test_plain_read_sends_no_notice(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            await client.list_tools()
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-read")))
            assert out["kind"] == "read"
            assert _list_changed(notes) == []

    asyncio.run(scenario())


def test_declined_switch_on_sends_no_notice(engine):
    async def scenario():
        with engine.begin() as conn:
            done = conn.execute(update(m.plugin_install).where(
                m.plugin_install.c.name == "exchange_rates").values(status="disabled"))
            assert done.rowcount == 1
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit, notes = Elicitation("accept"), Notes()
        async with Client(built.mcp_server, mode="legacy",
                          elicitation_callback=elicit, message_handler=notes) as client:
            await client.list_tools()
            task = asyncio.ensure_future(client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-decline")))
            await wait_for(lambda: elicit.requests)
            card = newest_card(built, "s-decline")
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/no")
            assert status == 200 and answered["state"] == "declined"
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "declined"
            assert _list_changed(notes) == []

    asyncio.run(scenario())
