"""Another person and the token on /mcp: a
person who may not approve gets card_waits at once with no request; /mcp
answers 401 without a token and lists the tools with one."""
from __future__ import annotations

import asyncio
import http.client
import json
import socket
import threading
import time

from mcp import Client
from sqlalchemy import select

from erpclaw_books_server.app import build_app
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import (INVOICE, Elicitation, build_open,
                                       latest_approval, meta, pictures,
                                       tool_payload)
import pytest


def _clerk(engine):
    with engine.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft"], [cid])
    return door.person(engine, "clerk")


@pytest.mark.postgres_only("roles and grants")
def test_person_without_approve_right_waits_for_another(engine):
    async def scenario():
        clerk = _clerk(engine)
        built = build_open(engine, clerk)
        elicit = Elicitation("accept")
        with pictures() as pic:
            async with Client(built.mcp_server, mode="legacy",
                              elicitation_callback=elicit) as client:
                result = await client.call_tool("create_invoice", dict(INVOICE),
                                                meta=meta("s-clerk"))
                out = tool_payload(result)
                assert out == {"kind": "card_waits", "action": "create_invoice",
                               "waits_for": "another person",
                               "text": "The card is ready. It waits for a person who may approve it."}
                assert elicit.requests == []
                card_id, digest = latest_approval(pic)
                blob = json.dumps(out)
                assert card_id not in blob and digest not in blob
                assert "http://127.0.0.1:8001/a/" not in blob
                result = await client.call_tool("get_approval_status", {}, meta=meta("s-clerk"))
                assert tool_payload(result) == {"kind": "card_status", "status": "waits",
                                                "waits_for": "another person"}

    asyncio.run(scenario())


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_mcp_needs_token_and_lists_tools_with_one(engine):
    import uvicorn

    from test_books_server_helpers import make_settings

    with engine.begin() as conn:
        token = administration.issue_token(conn, "owner")
    port = _free_port()
    built = build_app(engine, settings=make_settings(
        listen=f"127.0.0.1:{port}", host="127.0.0.1", port=port,
        public_url=f"http://127.0.0.1:{port}"))
    server = uvicorn.Server(uvicorn.Config(built.app, host="127.0.0.1", port=port,
                                           log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)

        def post(body, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            conn.request("POST", "/mcp", body=json.dumps(body),
                         headers={"Content-Type": "application/json",
                                  "Accept": "application/json, text/event-stream",
                                  **(headers or {})})
            return conn.getresponse()

        hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "probe", "version": "0"}}}
        assert post(hello).status == 401
        assert post(hello, {"Authorization": "Bearer wrong"}).status == 401

        auth = {"Authorization": f"Bearer {token}"}
        response = post(hello, auth)
        assert response.status == 200
        session = response.getheader("mcp-session-id")
        assert session
        assert '"name":"books"' in response.read().decode().replace(" ", "")
        response = post({"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {**auth, "mcp-session-id": session})
        assert response.status == 202
        response.read()
        response = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                        {**auth, "mcp-session-id": session})
        assert response.status == 200
        body = response.read().decode()
        assert "get_approval_status" in body and "create_invoice" in body
    finally:
        server.should_exit = True
        thread.join(timeout=15)
