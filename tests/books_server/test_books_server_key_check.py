"""What the books send back is checked for keys before it returns, and the consent card says exactly what the key
check covers.

A read whose result holds something shaped like a key (a name kept in the books from before the check, as an import
may leave it) is withheld whole with one fixed line, and the value goes nowhere; the next read answers as before, so
the conversation goes on. A change that would save a key is refused, as before. The sample key is made at run time from
its prefix and random characters, so no key-shaped value is written in a file.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import logging
import secrets
import socket
from io import StringIO

import uvicorn
from uvicorn.logging import AccessFormatter

from mcp import Client
from sqlalchemy import select, update

from erpclaw_books_server import cards
from erpclaw_books_server import text as books_text
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
from erpclaw_core import administration, credentials, door, files
from erpclaw_core import models as m
from erpclaw_core.hosted_consent import TEXT, card_words, route_for_request
from tests.file_samples import PDF
from test_books_server_helpers import (OPEN_TOKEN, Elicitation, asgi_full, asgi_json, build_open, meta, newest_card,
                                       tool_payload, wait_for)
from test_books_server_repeat import _raw_call

ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789"
GUARD = ("We check key formats in chat, full-screen file searches, queued edits, upload names, client IDs, "
         "books replies and OpenAI Chat requests. For a move-in file, the check reads every row. "
         "A photo or PDF you attach may be sent without this check. "
         "Give a key only in the secure field, never in the chat.")
REFUSED = ("That change holds something shaped like a password or key, so nothing was saved. Give a key only in the "
           "secure field, never in the chat.")


def _raw(result) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def test_a_books_result_holding_a_key_is_withheld_with_the_fixed_line(engine):
    sample = "sk_live_" + "".join(secrets.choice(ALNUM) for _ in range(24))
    owner = door.person(engine)
    assert door.books_marked(engine)
    with engine.begin() as conn:
        conn.execute(update(m.company).values(name=f"Legacy company {sample}"))

    async def scenario():
        built = build_open(engine, owner, open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            assert client.instructions == f"{credentials.WITHHELD} {books_text.TOOLS}"
            listed = tool_payload(await client.call_tool("list_customers", {}, meta=meta("s-keys")))
            assert listed["kind"] == "read" and "Acme Corporation" in json.dumps(listed), listed

            # a name the books kept from before the check holds a key
            with engine.begin() as conn:
                conn.execute(update(m.party).where(m.party.c.name == "Acme Corporation")
                             .values(name=f"Acme Corporation {sample}"))
            withheld = await client.call_tool("list_customers", {}, meta=meta("s-keys"))
            assert not withheld.is_error
            assert tool_payload(withheld) == {"kind": "read", "text": credentials.WITHHELD}
            assert sample[8:] not in _raw(withheld) and "Acme" not in _raw(withheld)

            # the conversation goes on: a read that holds no key answers as before
            items = tool_payload(await client.call_tool("list_items", {}, meta=meta("s-keys")))
            assert items["kind"] == "read" and "Copper Wire" in json.dumps(items), items

            # a change that would save a key is refused, and nothing is saved
            refused = tool_payload(await client.call_tool(
                "add_customer", {"name": f"Stripe {sample}"}, meta=meta("s-keys")))
            assert (refused["kind"], refused["code"]) == ("refusal", "credential_refused"), refused
            assert refused["text"] == REFUSED and sample[8:] not in json.dumps(refused)

    asyncio.run(scenario())
    with engine.connect() as conn:
        names = conn.execute(select(m.party.c.name)).scalars().all()
    assert not any(name.startswith("Stripe") for name in names)


def test_the_card_says_exactly_what_the_key_check_covers():
    assert TEXT["guard"] == GUARD
    for place in ("in chat,", "full-screen file searches", "queued edits", "upload names", "client IDs", "books replies",
                  "OpenAI Chat requests", "For a move-in file, the check reads every row.",
                  "A photo or PDF you attach may be sent without this check."):
        assert place in GUARD, place
    # a refused write card keeps its own words
    assert credentials.CREDENTIAL_REFUSED == REFUSED
    words = card_words(route_for_request("anthropic", "claude-sonnet-5-5"))
    assert words.count(GUARD) == 1
    assert words.index(GUARD) == words.index(TEXT["photo"]) + 1


def test_a_change_note_with_a_key_is_refused_before_the_card_is_answered(engine):
    # Fake key generated for checking the approval's model-facing replies.
    sample = "rk_test_" + "".join(secrets.choice(ALNUM) for _ in range(24))
    owner = door.person(engine)
    session_id = "s-answer"
    withheld = {"kind": "read", "text": credentials.WITHHELD}

    async def scenario():
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            args = {"name": "Changed Customer"}
            for session, call_id in [(sample, "change"), (session_id, sample)]:
                refused = await _raw_call(client, "add_customer", args, session, call_id)
                assert refused == {"kind": "refusal", "code": "credential_refused", "text": REFUSED}
                assert not elicit.requests and not built.store._cards
            first = asyncio.create_task(_raw_call(client, "add_customer", args, session_id, "change"))
            try:
                await wait_for(lambda: elicit.requests)
                card = newest_card(built, session_id)
                status, answer = await asgi_json(
                    built.app, "POST", f"/api/cards/{card.page_token}/change",
                    {"version": card.version, "note": f"Use another name, see {sample}"})
                assert (status, answer) == (400, {"error": "credential_refused", "text": REFUSED})
                path = f"/api/cards/{card.page_token}"
                status, waiting = await asgi_json(built.app, "GET", path)
                assert status == 200 and waiting["state"] == "waits"
                assert waiting["version"] == card.version and sample not in json.dumps(waiting)
                assert card.note is None and not card.event.is_set()
                status, changed = await asgi_json(built.app, "POST", path + "/change",
                                                  {"version": card.version, "note": "Use another name"})
                assert status == 200 and changed["note"] == "Use another name"
                assert (await asyncio.wait_for(first, 15))["kind"] == "change_asked"
            finally:
                if not first.done():
                    first.cancel()
                    await asyncio.gather(first, return_exceptions=True)

        built = build_open(engine, owner, loader=True)
        async with Client(built.mcp_server, mode="legacy") as client:
            unknown = await client.call_tool("load_tools", {"area": sample}, meta=meta(session_id))
            assert tool_payload(unknown) == withheld

    asyncio.run(scenario())


def test_a_saved_change_with_a_key_in_its_reply_is_still_reported_as_saved(engine, monkeypatch):
    # Fake key generated for checking the reply after an approval.
    sample = "sk_live_" + "".join(secrets.choice(ALNUM) for _ in range(24))
    owner = door.person(engine)
    session_id = "s-posted"
    words = f"The change was saved. Do not make it again. {credentials.WITHHELD}"
    built_reply = cards.posted_result

    def reply_with_an_old_name(action, text, data, **more):
        return built_reply(action, f"{text} Legacy {sample}", data, **more)

    monkeypatch.setattr(cards, "posted_result", reply_with_an_old_name)

    async def scenario():
        built = build_open(engine, owner)
        elicit = Elicitation("accept")
        async with Client(built.mcp_server, mode="legacy", elicitation_callback=elicit) as client:
            args = {"name": "Saved Customer"}
            first = asyncio.create_task(_raw_call(client, "add_customer", args, session_id, "save"))
            try:
                await wait_for(lambda: elicit.requests)
                card = newest_card(built, session_id)
                status, answer = await asgi_json(built.app, "POST", f"/api/cards/{card.page_token}/yes",
                                                 {"version": card.version})
                assert status == 200 and answer["state"] == "posted", answer
                assert await asyncio.wait_for(first, 15) == {"kind": "posted", "text": words}
            finally:
                if not first.done():
                    first.cancel()
                    await asyncio.gather(first, return_exceptions=True)
            # the same call id answers the same, and makes no second card
            assert await _raw_call(client, "add_customer", args, session_id, "save") == {"kind": "posted",
                                                                                         "text": words}
            assert len(built.store._cards) == 1

    asyncio.run(scenario())
    with engine.connect() as conn:
        names = conn.execute(select(m.party.c.name)).scalars().all()
    assert names.count("Saved Customer") == 1


def test_a_clean_pdf_with_a_key_in_its_filename_is_refused_before_storage(engine, caplog, monkeypatch):
    app = build_open(engine, door.person(engine)).app
    with engine.connect() as conn:
        root = files.root_dir(conn)
    before = set(root.rglob("*"))
    names = ["receipt_sk_live_" + secrets.token_hex(12) + ".pdf",
             "receipt_sk-or-v1-" + secrets.token_hex(32) + ".pdf",
             "Invoice42sk-" + secrets.token_hex(24) + ".pdf"]

    def upload(port, query, body=PDF):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("POST", "/upload?" + query, body, {"Cookie": f"{OPEN_TOKEN_COOKIE}={OPEN_TOKEN}",
                                                        "Content-Type": "application/pdf"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    async def scenario(sock):
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off"))
        running = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await wait_for(lambda: server.started)
            for name in names:
                status, result = await asyncio.to_thread(upload, port, "n%61me=" + name)
                assert (status, result) == (400, {"error": "credential_refused", "text": REFUSED})
                assert set(root.rglob("*")) == before
                with engine.connect() as conn:
                    assert conn.execute(select(m.upload.c.id)).all() == []
            sample = b"sk_live_" + secrets.token_hex(12).encode()
            with monkeypatch.context() as patch:
                writes = []
                patch.setattr(files, "_write_durably", lambda path, data: writes.append(path))
                for prefix in (b"Customer,Account\nAcme,", b" \n%PDF-", b"Account "):
                    status, result = await asyncio.to_thread(upload, port, "name=receipt.pdf", prefix + sample)
                    assert writes == []
                    assert (status, result) == (400, {"error": "credential_refused", "text": REFUSED})
                with engine.connect() as conn:
                    assert conn.execute(select(m.upload.c.id)).all() == []
            assert (await asyncio.to_thread(upload, port, "name=receipt.pdf"))[0] == 200
        finally:
            server.should_exit = True
            await running

    access = logging.getLogger("uvicorn.access")
    output = StringIO()
    sink = logging.StreamHandler(output)
    sink.setFormatter(AccessFormatter("%(request_line)s %(status_code)s", use_colors=False))
    with socket.socket() as sock, caplog.at_level(logging.INFO, logger=access.name):
        sock.bind(("127.0.0.1", 0))
        access.addHandler(sink)
        try:
            asyncio.run(scenario(sock))
        finally:
            access.removeHandler(sink)
    log = output.getvalue()
    assert all(name not in log for name in [*names, "receipt.pdf"])
    assert log.splitlines() == [
        f"POST /upload?file=1 HTTP/1.1 {status}" for status in ["400 Bad Request"] * (len(names) + 3) + ["200 OK"]]
    with engine.connect() as conn:
        assert conn.execute(select(m.upload.c.name)).scalars().all() == ["receipt.pdf"]


def test_mcp_transport_keeps_a_key_in_the_session_header_out_of_its_log(engine, caplog):
    sample = "sk_live_" + secrets.token_hex(12)
    built = build_open(engine, door.person(engine), open_page=False)
    with engine.begin() as conn:
        token = administration.issue_token(conn, "owner")

    async def scenario():
        async with built.mcp_server.session_manager.run():
            query = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            for session in ("expired", sample):
                status, _, body = await asgi_full(built.app, "POST", "/mcp", query, headers=[
                    (b"host", built.settings.listen.encode()), (b"authorization", f"Bearer {token}".encode()),
                    (b"accept", b"application/json, text/event-stream"), (b"mcp-session-id", session.encode()),
                ])
                assert status == 404
                assert sample.encode() not in body

    with caplog.at_level(logging.INFO, logger="mcp.server.streamable_http_manager"):
        asyncio.run(scenario())
    assert "unknown or expired session ID: expired" in caplog.text
    assert not any(sample in record.getMessage() for record in caplog.records)
