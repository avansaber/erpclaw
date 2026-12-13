"""In the open mode the server answers loopback
hosts only.

The server checks the listen and public addresses once, at start. A proxy or a
tunnel in front of the loopback port is not seen there: it connects from the
machine itself. It passes the outside name in the Host header, so in the open
mode each request whose Host header is not a loopback address (127.0.0.1,
::1 or localhost, with any port) gets 403, on every route: the page, its
API, the exports, the health check and the tool server. With the open mode
off, nothing changes.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from erpclaw_books_server import cards
from erpclaw_books_server.app import NOT_LOOPBACK, host_is_loopback
from erpclaw_core import door
from test_books_server_helpers import (INVOICE, build_open, changed, make_settings, picture,
                                       pictures)

OUTSIDE = "books.example.com"
LOOPBACK = "127.0.0.1:8001"
REFUSED = {"error": NOT_LOOPBACK}

OUTSIDE_HOSTS = [
    "books.example.com",
    "books.example.com:443",
    "127.0.0.1.nip.io:8001",
    "localhost.example.com",
    "localhost.",
    "10.0.0.5:8001",
    "0.0.0.0:8001",
    "[2001:db8::1]:8001",
    "[127.0.0.1]:8001",
    "[localhost]:8001",
    "[::1]x",
    "::1:8001",
    "127.0.0.1:",
    "127.0.0.1:80a",
    "user@127.0.0.1",
    "",
]

LOOPBACK_HOSTS = [
    "127.0.0.1:8001",
    "127.0.0.1",
    "127.0.0.1:65535",
    "localhost:8001",
    "localhost",
    "LOCALHOST:9",
    "[::1]:8001",
    "[::1]",
    "::1",
]

MCP_INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "made-up-client", "version": "1"}}}


def _routes(token: str) -> list[tuple[str, str, dict | None]]:
    """Every route of the web program, as a client calls it."""
    return [("GET", f"/a/{token}", None),
            ("GET", f"/api/cards/{token}", None),
            ("GET", f"/api/cards/{token}/photo", None),
            ("POST", f"/api/cards/{token}/yes", {"version": 1}),
            ("POST", f"/api/cards/{token}/no", {"version": 1}),
            ("POST", f"/api/cards/{token}/change", {"note": "make it 3", "version": 1}),
            ("GET", "/waiting", None),
            ("GET", "/api/waiting", None),
            ("GET", "/sign-in", None),
            ("POST", "/api/sign-in", {"name": "owner", "code": "000000"}),
            ("POST", "/api/sign-out", {}),
            ("GET", "/api/me", None),
            ("GET", "/exports", None),
            ("GET", "/exports/books.zip", None),
            ("GET", "/health", None),
            ("POST", "/mcp", MCP_INITIALIZE),
            ("GET", "/mcp", None),
            ("GET", "/nowhere", None)]


async def _call(app, method: str, path: str, body: dict | None = None,
                hosts: tuple[str, ...] = (LOOPBACK,)) -> tuple[int, bytes]:
    """One HTTP request to the web program, with the given Host headers
    (none when ``hosts`` is empty)."""
    raw = b"" if body is None else json.dumps(body).encode()
    headers = [(b"host", host.encode("latin-1")) for host in hosts]
    headers += [(b"content-type", b"application/json"),
                (b"accept", b"application/json, text/event-stream"),
                (b"content-length", str(len(raw)).encode())]
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": headers, "client": ("127.0.0.1", 50000),
             "server": ("127.0.0.1", 8001)}
    messages: list = []

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return status, payload


def _owner_card(engine, built) -> str:
    """The owner prepares an invoice through the door; the server stores its
    card, as the waiting list does. Its page token."""
    card = door.act(engine, "create_invoice", dict(INVOICE), door.person(engine))
    assert card["kind"] == "card"
    return cards.ensure_card(built.store, card, cards.normalize_valid_for(600)).page_token


@pytest.mark.parametrize("host", LOOPBACK_HOSTS)
def test_a_loopback_host_value(host):
    assert host_is_loopback(host) is True


@pytest.mark.parametrize("host", OUTSIDE_HOSTS)
def test_an_outside_host_value(host):
    assert host_is_loopback(host) is False


def test_open_mode_refuses_an_outside_host_on_every_route(engine):
    async def scenario():
        built = build_open(engine, door.person(engine))
        token = _owner_card(engine, built)
        with pictures() as pic:
            before = picture(pic)
            for method, path, body in _routes(token):
                status, payload = await _call(built.app, method, path, body, hosts=(OUTSIDE,))
                assert status == 403, (method, path, payload)
                assert json.loads(payload) == REFUSED, (method, path)
            assert not changed(before, picture(pic))
        card = built.store.by_token(token, cards.utcnow())
        assert card.state == cards.WAITS and card.answered_by is None
        # The same Yes through a loopback host posts the card.
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
        from test_books_server_helpers import asgi_full

        cookie = f"{OPEN_TOKEN_COOKIE}={built.settings.open_token}".encode()
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{token}/yes", {"version": card.version},
            headers=[(b"host", LOOPBACK.encode()), (b"cookie", cookie)])
        assert status == 200
        assert json.loads(payload)["state"] == "posted"

    asyncio.run(scenario())


@pytest.mark.parametrize("host", ["books.example.com:8001", "127.0.0.1.nip.io:8001",
                                  "localhost.example.com", "[2001:db8::1]:8001"])
def test_open_mode_refuses_each_outside_host_on_the_page_api_and_tool_server(engine, host):
    async def scenario():
        built = build_open(engine, door.person(engine))
        token = _owner_card(engine, built)
        for method, path, body in [("GET", f"/a/{token}", None),
                                   ("GET", f"/api/cards/{token}", None),
                                   ("POST", "/mcp", MCP_INITIALIZE)]:
            status, payload = await _call(built.app, method, path, body, hosts=(host,))
            assert status == 403, (method, path)
            assert json.loads(payload) == REFUSED

    asyncio.run(scenario())


@pytest.mark.parametrize("host", LOOPBACK_HOSTS)
def test_open_mode_answers_a_loopback_host(engine, host):
    async def scenario():
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
        from test_books_server_helpers import asgi_full

        built = build_open(engine, door.person(engine))
        token = _owner_card(engine, built)
        cookie = f"{OPEN_TOKEN_COOKIE}={built.settings.open_token}".encode()
        status, payload = await _call(built.app, "GET", "/health", hosts=(host,))
        assert (status, json.loads(payload)) == (200, {"ok": True})
        status, _, payload = await asgi_full(
            built.app, "GET", f"/a/{token}",
            headers=[(b"host", host.encode("latin-1")), (b"cookie", cookie)])
        assert status == 200 and "Yes, go ahead" in payload.decode()
        status, _, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{token}",
            headers=[(b"host", host.encode("latin-1")), (b"cookie", cookie)])
        assert status == 200 and json.loads(payload)["state"] == cards.WAITS
        # The tool server answers: it asks for its token, it does not refuse the host.
        status, payload = await _call(built.app, "POST", "/mcp", MCP_INITIALIZE, hosts=(host,))
        assert status == 401, payload

    asyncio.run(scenario())


def test_open_mode_refuses_an_outside_host_beside_a_loopback_one(engine):
    async def scenario():
        built = build_open(engine, door.person(engine))
        for hosts in [(LOOPBACK, OUTSIDE), (OUTSIDE, LOOPBACK)]:
            status, payload = await _call(built.app, "GET", "/health", hosts=hosts)
            assert status == 403 and json.loads(payload) == REFUSED

    asyncio.run(scenario())


def test_open_mode_answers_a_request_with_no_host_header(engine):
    """HTTP/1.1 requires the Host header, so a browser, a proxy and a tunnel
    always send one. A request without it names no outside host."""
    async def scenario():
        built = build_open(engine, door.person(engine))
        status, payload = await _call(built.app, "GET", "/health", hosts=())
        assert (status, json.loads(payload)) == (200, {"ok": True})

    asyncio.run(scenario())


def test_open_mode_closes_a_websocket_from_an_outside_host(engine):
    async def scenario():
        built = build_open(engine, door.person(engine))
        scope = {"type": "websocket", "scheme": "ws", "path": "/mcp", "raw_path": b"/mcp",
                 "query_string": b"", "headers": [(b"host", OUTSIDE.encode())],
                 "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8001),
                 "subprotocols": []}
        sent: list = []
        queue = [{"type": "websocket.connect"}]

        async def receive():
            return queue.pop(0) if queue else {"type": "websocket.disconnect", "code": 1000}

        async def send(message):
            sent.append(message)

        await built.app(scope, receive, send)
        assert sent and sent[0]["type"] == "websocket.close" and sent[0]["code"] == 1008

    asyncio.run(scenario())


def test_with_the_open_mode_off_nothing_changes(engine):
    """Without the open mode an outside host gets the same answer as before
    on every route: the Host check is not there."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_page=False)
        token = _owner_card(engine, built)
        for method, path, body in _routes(token):
            if path == "/mcp":
                continue  # the tool server's own check of the host; see below
            outside = await _call(built.app, method, path, body, hosts=(OUTSIDE,))
            loopback = await _call(built.app, method, path, body, hosts=(LOOPBACK,))
            none = await _call(built.app, method, path, body, hosts=())
            assert outside == loopback == none, (method, path)
            assert NOT_LOOPBACK.encode() not in outside[1]
        status, payload = await _call(built.app, "GET", "/health", hosts=(OUTSIDE,))
        assert (status, json.loads(payload)) == (200, {"ok": True})
        status, payload = await _call(built.app, "GET", f"/api/cards/{token}", hosts=(OUTSIDE,))
        assert (status, json.loads(payload)) == (401, {"error": "sign_in_needed"})
        for method in ("GET", "POST"):
            status, payload = await _call(built.app, method, "/mcp",
                                          MCP_INITIALIZE if method == "POST" else None,
                                          hosts=(OUTSIDE,))
            assert NOT_LOOPBACK.encode() not in payload, method
            assert status != 403, method

    asyncio.run(scenario())


def test_the_open_mode_check_is_built_only_with_the_open_mode(engine):
    owner = door.person(engine)
    on = build_open(engine, owner)
    off = build_open(engine, owner, open_page=False)
    assert [m.cls.__name__ for m in on.app.user_middleware] == ["LoopbackHostOnly"]
    assert off.app.user_middleware == []
    assert make_settings().open_page is True


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _get(url: str, host: str | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url)
    if host is not None:
        request.add_header("Host", host)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_a_served_open_page_refuses_a_forwarded_outside_host(engine):
    """The server on a real loopback port, as the runner starts it: a request
    that a tunnel forwards (the outside name in Host) gets 403; the runner's
    own request (Host 127.0.0.1:port) is answered."""
    import uvicorn

    from erpclaw_books_server.app import build_app

    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    settings = make_settings(listen=f"127.0.0.1:{port}", port=port, public_url=url)
    owner = door.person(engine)
    built = build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
    server = uvicorn.Server(uvicorn.Config(built.app, host="127.0.0.1", port=port,
                                           log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

        token = _owner_card(engine, built)
        assert _get(f"{url}/health", None) == (200, b'{"ok":true}')
        assert _get(f"{url}/health", f"localhost:{port}") == (200, b'{"ok":true}')
        for path in ("/health", f"/a/{token}", f"/api/cards/{token}", "/mcp"):
            status, payload = _get(url + path, "books.example.com")
            assert status == 403, path
            assert json.loads(payload) == REFUSED
        request = urllib.request.Request(f"{url}/a/{token}")
        request.add_header(
            "Cookie", f"{OPEN_TOKEN_COOKIE}={built.settings.open_token}")
        with urllib.request.urlopen(request, timeout=10) as response:
            status, payload = response.status, response.read()
        assert status == 200 and "Yes, go ahead" in payload.decode()
    finally:
        server.should_exit = True
        thread.join(15)
