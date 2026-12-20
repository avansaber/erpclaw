"""Further behaviors: the chat
side saying no, a refused approval, a fresh card after the books changed,
input rules of the page, first answer wins, and --check."""
from __future__ import annotations

import asyncio
import json
import os

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server.app import main
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, Elicitation, asgi, asgi_json,
                                       build_open, changed,
                                       latest_approval, meta, newest_card,
                                       picture, pictures, tool_payload,
                                       wait_for)
import pytest
from conftest import PG_URL


def test_elicit_decline_declines_and_saves_nothing(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("decline")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                result = await client.call_tool(
                    "add_customer", {"name": "Chat No Customer"}, meta=meta("s-chatno"))
                out = tool_payload(result)
                assert out == {"kind": "declined", "action": "add_customer",
                               "text": "Not saved. Nothing changed in your books."}
                assert len(elicit.requests) == 1
                token = newest_card(built, "s-chatno").page_token
                status, shown = await asgi_json(built.app, "GET", f"/api/cards/{token}")
                assert shown["state"] == "declined"
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())


def test_elicit_cancel_declines_and_saves_nothing(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("cancel")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                result = await client.call_tool(
                    "add_customer", {"name": "Chat Cancel Customer"}, meta=meta("s-chatcancel"))
                out = tool_payload(result)
                assert out["kind"] == "declined" and out["action"] == "add_customer"
            after = picture(pic)
        assert set(changed(before, after)) == {"approval"}

    asyncio.run(scenario())


def test_refused_approval_ends_refused_with_refusal(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            before = picture(pic)
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "create_invoice", dict(INVOICE), meta=meta("s-refused")))
                await wait_for(lambda: elicit.requests)
                token = newest_card(built, "s-refused").page_token
                with engine.begin() as conn:
                    cid = conn.execute(select(m.company.c.id)).scalar_one()
                    administration.revoke(conn, "owner", ["approve"], cid)
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": newest_card(built, "s-refused").version})
                assert status == 200 and answered["state"] == "refused"
                assert answered["text"]
                result = await asyncio.wait_for(task, 15)
                out = tool_payload(result)
                assert out["kind"] == "refusal" and out["code"] == "invalidated"
                result = await client.call_tool("get_approval_status", {}, meta=meta("s-refused"))
                status = tool_payload(result)
                assert status["status"] == "answered"
                assert status["outcome"] == out
            after = picture(pic)
        assert "ledger_entry" not in changed(before, after)

    asyncio.run(scenario())


def test_books_changed_gives_fresh_card_then_posts(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        with pictures() as pic:
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                task = asyncio.ensure_future(client.call_tool(
                    "create_invoice", dict(INVOICE), meta=meta("s-fresh")))
                await wait_for(lambda: elicit.requests)
                token = newest_card(built, "s-fresh").page_token
                rename = door.act(engine, "change_item",
                                  {"item": "Copper Wire", "name": "Copper Wire XL"}, owner)
                assert rename["kind"] == "card"
                assert door.approve(engine, rename["card_id"], rename["digest"], owner)["kind"] == "posted"
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": newest_card(built, "s-fresh").version})
                assert status == 200 and answered["state"] == "waits"
                assert answered["replaces"] is True
                assert "Copper Wire XL" in json.dumps(answered["rows"])
                assert not task.done()
                status, page = await asgi(built.app, "GET", f"/a/{token}")
                assert "The books changed. This is the new card." in page.decode()
                status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/yes",
                                                   {"version": answered["version"]})
                assert status == 200 and answered["state"] == "posted"
                out = tool_payload(await asyncio.wait_for(task, 15))
                assert out["kind"] == "posted" and out["action"] == "create_invoice"

    asyncio.run(scenario())


def test_change_note_rules(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("add_customer", {"name": "Note Customer"},
                                            meta=meta("s-note"))
            token = newest_card(built, "s-note").page_token
            for bad in [None, {}, {"note": ""}, {"note": "x" * 501}, {"note": 5}]:
                status, _ = await asgi(built.app, "POST", f"/api/cards/{token}/change", bad)
                assert status == 400, bad
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/change",
                                               {"note": "y"})
            assert status == 200 and answered["state"] == "change_asked"
            result = await client.call_tool("add_customer", {"name": "Note Customer 2"},
                                            meta=meta("s-note2"))
            token = newest_card(built, "s-note2").page_token
            status, answered = await asgi_json(built.app, "POST", f"/api/cards/{token}/change",
                                               {"note": "z" * 500})
            assert status == 200 and answered["state"] == "change_asked"
            assert answered["note"] == "z" * 500

    asyncio.run(scenario())


def test_unknown_token_gets_404(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        for method, path, body in [
                ("GET", "/a/no-such-token", None),
                ("GET", "/api/cards/no-such-token", None),
                ("POST", "/api/cards/no-such-token/yes", None),
                ("POST", "/api/cards/no-such-token/no", None),
                ("POST", "/api/cards/no-such-token/change", {"note": "x"})]:
            status, _ = await asgi(built.app, method, path, body)
            assert status == 404, (method, path)

    asyncio.run(scenario())


def test_first_answer_wins(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        with pictures() as pic:
            async with Client(built.mcp_server, mode="legacy") as client:
                await client.call_tool("add_customer", {"name": "First Customer"},
                                       meta=meta("s-first"))
                token = newest_card(built, "s-first").page_token
                status, first = await asgi_json(built.app, "POST", f"/api/cards/{token}/no")
                assert first["state"] == "declined"
                settled = picture(pic)
                for path, body in [(f"/api/cards/{token}/yes",
                                    {"version": newest_card(built, "s-first").version}),
                                   (f"/api/cards/{token}/no", None),
                                   (f"/api/cards/{token}/change", {"note": "late"})]:
                    status, again = await asgi_json(built.app, "POST", path, body)
                    assert status == 200 and again["state"] == "declined"
                    assert "note" not in again
                assert picture(pic) == settled

    asyncio.run(scenario())


def test_status_without_conversation_is_none(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("get_approval_status", {})
            assert tool_payload(result) == {"kind": "card_status", "status": "none"}

    asyncio.run(scenario())


@pytest.mark.postgres_only("a PostgreSQL server URL in the check output")
def test_check_prints_settings_without_secrets(engine, monkeypatch, capsys):
    from sqlalchemy.engine import make_url

    password = make_url(PG_URL).password
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    assert main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "listen=127.0.0.1:8001" in out
    assert "public_url=http://127.0.0.1:8001" in out
    assert "tools=all" in out and "link_request=auto" in out and "open_page=off" in out
    assert "database=postgresql" in out
    assert "://" in out and "@" not in out
    assert password not in out
    assert "token" not in out.lower()


def test_check_refuses_bad_config(engine, monkeypatch, capsys):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", PG_URL)
    monkeypatch.setenv("ERPCLAW_BOOKS_TOOLS", "add_customer, run_payroll")
    assert main(["--check"]) == 2
    assert "run_payroll" in capsys.readouterr().out
    monkeypatch.delenv("ERPCLAW_BOOKS_TOOLS")
    monkeypatch.setenv("ERPCLAW_BOOKS_LINK_REQUEST", "bogus")
    assert main(["--check"]) == 2


def test_main_rejects_unknown_arguments(engine, capsys):
    assert main(["--help"]) == 2
    assert "usage" in capsys.readouterr().err


@pytest.mark.postgres_only("roles and grants")
def test_unapprovable_card_page_has_no_buttons(engine):
    async def scenario():
        from sqlalchemy import select

        with engine.begin() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
            administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
        clerk = door.person(engine, "clerk")
        built = build_open(engine, clerk)
        async with Client(built.mcp_server, mode="legacy") as client:
            await client.call_tool("create_invoice", dict(INVOICE), meta=meta("s-nobutton"))
            token = newest_card(built, "s-nobutton").page_token
            status, page = await asgi(built.app, "GET", f"/a/{token}")
            shown = page.decode()
            assert "You can prepare this, but another person must approve it." in shown
            assert "Yes, go ahead" not in shown

    asyncio.run(scenario())
