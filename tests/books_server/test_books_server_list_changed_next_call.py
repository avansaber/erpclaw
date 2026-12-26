"""A card answered on the page after its call ended: the next call tells the
chat program that the offered tools changed, before its result."""
from __future__ import annotations

import asyncio
import re

from conftest import drop_everything, empty_books
from mcp import Client
from sqlalchemy import select, update

from erpclaw_books_server import areas
from erpclaw_books_server.app import build_app
from erpclaw_core import administration, db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.plugins import MESSAGE_SLOTS, REGISTRY
from test_books_server_helpers import (Elicitation, Notes, asgi_json, build_open,
                                       make_settings, meta, newest_card,
                                       tool_payload, wait_for)
import pytest

SETUP_FIELDS = {"name": "Stark Manufacturing", "currency": "USD",
                "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"}
LIST_CHANGED = "notifications/tools/list_changed"
LINE = re.compile(r"^(?P<area>[a-z_]+)(?: \((?P<purpose>.*)\))?: (?P<tools>.+)$")
PRIYA_INVOICE = {
    "customer": "Initech",
    "items": [{"item": "Motor Housing Unit", "quantity": "3", "rate": "120.00"}],
}

pytestmark = pytest.mark.usefixtures("full_index")


def _list_changed(notes: Notes) -> list:
    return [item for item in notes.items if getattr(item, "method", "") == LIST_CHANGED]


def _by_name(listed) -> dict:
    return {tool.name: tool for tool in listed.tools}


def _index(tool) -> dict[str, list[str]]:
    """The loader's index: area -> tool names, from its description."""
    lines = tool.description.split("\n")
    assert lines[0] == areas.INTRO
    out = {}
    for line in lines[1:]:
        found = LINE.match(line)
        assert found, line
        assert found["area"] not in out
        out[found["area"]] = found["tools"].split(", ")
    return out


def _make_priya(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "Priya", ["view", "draft"], [cid])
    return door.person(engine, "Priya")


def _switch_off(engine, name: str) -> None:
    with engine.begin() as conn:
        done = conn.execute(update(m.plugin_install).where(
            m.plugin_install.c.name == name).values(status="disabled"))
        assert done.rowcount == 1


def _second_plugin(engine) -> str:
    """One more recorded plugin with no message slot, preferring bank_feeds."""
    with engine.connect() as conn:
        recorded = [name for name, status in conn.execute(
            select(m.plugin_install.c.name, m.plugin_install.c.status)).all()
            if status == "installed" and name != "exchange_rates"]
    candidates = [name for name in recorded
                  if name in REGISTRY.plugins
                  and not (MESSAGE_SLOTS & set(REGISTRY.plugins[name].slots))]
    assert candidates
    return "bank_feeds" if "bank_feeds" in candidates else sorted(candidates)[0]


@pytest.mark.postgres_only("roles and grants")
def test_switch_on_approved_by_another_person_notifies_on_next_call(engine):
    async def scenario():
        _switch_off(engine, "exchange_rates")
        priya = _make_priya(engine)
        built = build_open(engine, priya, open_page=True)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            before = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" not in before
            assert "switch_on_plugin" in before
            prepared = tool_payload(await client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-next-other")))
            assert prepared["kind"] == "card_waits"
            assert prepared["waits_for"] == "another person"
            card = newest_card(built, "s-next-other")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            task = asyncio.ensure_future(client.call_tool(
                "get_approval_status", {}, meta=meta("s-next-other")))
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["status"] == "answered"
            assert out["outcome"]["kind"] == "posted"
            assert len(_list_changed(notes)) == 1
            again = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-next-other")))
            assert again["kind"] == "read"
            assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_own_card_answered_on_the_page_later_notifies_on_next_call(engine):
    async def scenario():
        _switch_off(engine, "exchange_rates")
        owner = door.person(engine)
        built = build_open(engine, owner, link_request="off")
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            before = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" not in before
            prepared = tool_payload(await client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-next-own")))
            assert prepared["kind"] == "card_waits"
            assert prepared["waits_for"] == "you"
            assert prepared["link"].startswith(built.settings.public_url + "/a/")
            card = newest_card(built, "s-next-own")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-next-own")))
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "read" and out["action"] == "get_metric"
            assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_set_up_answered_on_the_page_later_notifies_on_next_call():
    async def scenario(eng):
        owner = door.person(eng)
        built = build_open(eng, owner, link_request="off")
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            before = {tool.name for tool in (await client.list_tools()).tools}
            assert before == {"set_up_company", "get_approval_status"}
            prepared = tool_payload(await client.call_tool(
                "set_up_company", dict(SETUP_FIELDS), meta=meta("s-next-setup")))
            assert prepared["kind"] == "card_waits"
            assert prepared["waits_for"] == "you"
            card = newest_card(built, "s-next-setup")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            task = asyncio.ensure_future(client.call_tool(
                "get_approval_status", {}, meta=meta("s-next-setup")))
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "record_opening_position" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["status"] == "answered"
            assert out["outcome"]["kind"] == "posted"
            assert len(_list_changed(notes)) == 1

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng)
        asyncio.run(scenario(eng))
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_switch_on_by_another_person_with_the_loader_notifies(engine):
    async def scenario():
        _switch_off(engine, "exchange_rates")
        second = _second_plugin(engine)
        _switch_off(engine, second)
        priya = _make_priya(engine)
        built = build_app(engine, settings=make_settings(loader=True),
                          person_resolver=lambda ctx: door.person(engine, "Priya"))
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            listed = _by_name(await client.list_tools())
            names_before = set(listed)
            assert "get_exchange_rate" not in names_before
            assert "switch_on_plugin" in names_before
            all_indexed = [name for tools in _index(listed["load_tools"]).values()
                           for name in tools]
            assert "get_exchange_rate" not in all_indexed
            prepared = tool_payload(await client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-next-loader")))
            assert prepared["kind"] == "card_waits"
            assert prepared["waits_for"] == "another person"
            card = newest_card(built, "s-next-loader")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-next-loader")))
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = _by_name(await client.list_tools())
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "read" and out["action"] == "get_metric"
            assert len(_list_changed(notes)) == 1
            assert set(after) == names_before
            assert "get_exchange_rate" in _index(after["load_tools"])["ledger"]
            enum = after["switch_on_plugin"].input_schema["properties"]["plugin"]["enum"]
            assert second in enum

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_approval_that_changes_no_tools_sends_no_notice(engine):
    async def scenario():
        priya = _make_priya(engine)
        built = build_open(engine, priya, open_page=True)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            await client.list_tools()
            prepared = tool_payload(await client.call_tool(
                "create_invoice", dict(PRIYA_INVOICE), meta=meta("s-next-invoice")))
            assert prepared["kind"] == "card_waits"
            assert prepared["waits_for"] == "another person"
            card = newest_card(built, "s-next-invoice")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            assert answered["data"]["total"] == "360.00"
            out = tool_payload(await client.call_tool(
                "get_approval_status", {}, meta=meta("s-next-invoice")))
            assert out["status"] == "answered"
            assert out["outcome"]["kind"] == "posted"
            assert _list_changed(notes) == []

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_switch_on_outside_the_allow_list_sends_no_notice(engine):
    async def scenario():
        _switch_off(engine, "exchange_rates")
        priya = _make_priya(engine)
        built = build_open(engine, priya, tools=("get_metric",))
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            await client.list_tools()
            with engine.begin() as conn:
                done = conn.execute(update(m.plugin_install).where(
                    m.plugin_install.c.name == "exchange_rates").values(status="installed"))
                assert done.rowcount == 1
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-next-allow")))
            assert out["kind"] == "read"
            assert _list_changed(notes) == []

    asyncio.run(scenario())


@pytest.mark.postgres_only("roles and grants")
def test_rights_change_and_switch_on_send_one_notice(engine):
    async def scenario():
        _switch_off(engine, "exchange_rates")
        _make_priya(engine)
        built = build_app(engine, settings=make_settings(open_page=True),
                          person_resolver=lambda ctx: door.person(engine, "Priya"))
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            await client.list_tools()
            prepared = tool_payload(await client.call_tool(
                "switch_on_plugin", {"plugin": "exchange_rates"}, meta=meta("s-next-both")))
            assert prepared["kind"] == "card_waits"
            assert prepared["waits_for"] == "another person"
            card = newest_card(built, "s-next-both")
            status, answered = await asgi_json(built.app, "POST",
                                               f"/api/cards/{card.page_token}/yes",
                                               {"version": card.version})
            assert status == 200 and answered["state"] == "posted"
            with engine.begin() as conn:
                company_id = conn.execute(select(m.company.c.id)).scalar_one()
                administration.grant(conn, "Priya", ["export"], company_id)
            task = asyncio.ensure_future(client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-next-both")))
            await wait_for(lambda: _list_changed(notes))
            assert not task.done(), "the result returned before the chat program relisted"
            after = {tool.name for tool in (await client.list_tools()).tools}
            assert "get_exchange_rate" in after
            out = tool_payload(await asyncio.wait_for(task, 15))
            assert out["kind"] == "read" and out["action"] == "get_metric"
            assert len(_list_changed(notes)) == 1

    asyncio.run(scenario())


def test_plain_call_builds_no_list(engine, monkeypatch):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        notes = Notes()
        calls: list = []
        original = door.tools

        def counting(eng, person):
            calls.append(person.get("id"))
            return original(eng, person)

        monkeypatch.setattr(door, "tools", counting)
        async with Client(built.mcp_server, mode="legacy",
                          message_handler=notes) as client:
            await client.list_tools()
            calls.clear()
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables"}, meta=meta("s-next-plain")))
            assert out["kind"] == "read"
            assert calls == []
            assert _list_changed(notes) == []

    asyncio.run(scenario())
