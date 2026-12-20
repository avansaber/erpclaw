"""The open mode needs the token of each start, refuses proxies and
outside origins, and the approval record says "open mode".

The open gate reads only Host. A default nginx ``proxy_pass`` sends a loopback Host
and no forwarded header, so the open page answers an outside client with no
sign-in. The fix, as Jupyter does: the open-mode token of each start
(random, printed in the start line, written to a 0600 file in the state
folder). The start command opens the page once with it in the URL; the page
then keeps it in a cookie (HttpOnly, SameSite=Strict) and drops it from the
address. A request without the right token gets 403. A request that carries
``Forwarded``, ``X-Forwarded-For``, ``X-Forwarded-Host`` or ``X-Real-IP``
is refused, and a write or a websocket whose ``Origin`` is not a loopback
address is refused. An approval in the open mode leaves an approval record
that says "open mode", in the same transaction as the approval.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import logging
import stat
import threading
import time

import pytest
from sqlalchemy import select

from erpclaw_books_server import cards
from erpclaw_books_server.app import NOT_DIRECT, NOT_LOCAL_ORIGIN, origin_is_loopback
from erpclaw_books_server.page import OPEN_TOKEN_NEEDED
from erpclaw_books_server.settings import (
    OPEN_TOKEN_COOKIE,
    mint_open_token,
    open_token_file,
    open_token_for_url,
    read_open_token,
    write_open_token,
)
from erpclaw_core import administration, door
from erpclaw_core import models as m
from test_books_server_helpers import INVOICE, asgi_full, build_open, make_settings

TOKEN = "7" * 43
WRONG = "8" * 43
LOOPBACK = "127.0.0.1:8001"
OUTSIDE_ORIGIN = "https://books.example.com"


def _cookie(token: str = TOKEN) -> list:
    return [(b"cookie", f"{OPEN_TOKEN_COOKIE}={token}".encode())]


def _host(value: str = LOOPBACK) -> list:
    return [(b"host", value.encode("latin-1"))]


def _card_token(engine, built) -> tuple[str, str]:
    """The owner prepares an invoice through the door; the server stores its
    card, as the waiting list does. The card id and the page token."""
    card = door.act(engine, "create_invoice", dict(INVOICE), door.person(engine))
    assert card["kind"] == "card"
    stored = cards.ensure_card(built.store, card, cards.normalize_valid_for(600))
    return card["card_id"], stored.page_token


def _audit_rows(engine, card_id: str) -> list:
    with engine.connect() as conn:
        return list(conn.execute(select(
            m.audit_log.c.actor, m.audit_log.c.action).where(
            m.audit_log.c.approval_id == card_id)).all())


def test_proxy_request_with_loopback_host_and_no_token_is_refused(engine):
    """A default proxy_pass: a loopback Host, no forwarded header, no
    token. Every page route answers 403 and nothing is approved."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        card_id, token = _card_token(engine, built)
        for method, path, body in [
                ("GET", f"/api/cards/{token}", None),
                ("GET", f"/a/{token}", None),
                ("POST", f"/api/cards/{token}/yes", {"version": 1}),
                ("POST", f"/api/cards/{token}/no", {"version": 1}),
                ("POST", f"/api/cards/{token}/change", {"note": "x", "version": 1}),
                ("GET", "/waiting", None),
                ("GET", "/api/waiting", None),
                ("GET", "/sign-in", None),
                ("GET", "/exports", None)]:
            status, _, payload = await asgi_full(
                built.app, method, path, body, headers=_host())
            assert status == 403, (method, path, payload)
            assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}, (method, path)
        assert built.store.by_token(token, cards.utcnow()).state == cards.WAITS
        assert _audit_rows(engine, card_id) == []

    asyncio.run(scenario())


def test_with_the_token_it_works(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        card_id, token = _card_token(engine, built)
        status, _, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{token}", headers=_host() + _cookie())
        assert status == 200
        shown = json.loads(payload)
        assert shown["state"] == "waits"
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{token}/yes", {"version": shown["version"]},
            headers=_host() + _cookie())
        assert status == 200
        answered = json.loads(payload)
        assert answered["state"] == "posted"
        assert answered["approved_by"] == "owner"

    asyncio.run(scenario())


@pytest.mark.parametrize("name", ["Forwarded", "X-Forwarded-For",
                                  "X-Forwarded-Host", "X-Real-IP"])
def test_each_forwarded_header_is_refused(engine, name):
    """A proxy that hides the outside Host behind a loopback one still
    shows a forwarded header: refused on every route, token or not."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        _, token = _card_token(engine, built)
        headers = _host() + _cookie() + [(name.lower().encode(), b"203.0.113.7")]
        for method, path, body in [("GET", f"/api/cards/{token}", None),
                                   ("POST", f"/api/cards/{token}/yes", {"version": 1}),
                                   ("GET", "/health", None)]:
            status, _, payload = await asgi_full(built.app, method, path, body,
                                                 headers=headers)
            assert status == 403, (method, path, payload)
            assert json.loads(payload) == {"error": NOT_DIRECT}, (method, path)
        assert built.store.by_token(token, cards.utcnow()).state == cards.WAITS

    asyncio.run(scenario())


def test_post_with_outside_origin_is_refused(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        _, token = _card_token(engine, built)
        headers = _host() + _cookie() + [(b"origin", OUTSIDE_ORIGIN.encode())]
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{token}/yes", {"version": 1},
            headers=headers)
        assert status == 403
        assert json.loads(payload) == {"error": NOT_LOCAL_ORIGIN}
        assert built.store.by_token(token, cards.utcnow()).state == cards.WAITS
        # A read with one is answered: only writes and websockets are checked.
        status, _, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{token}", headers=headers)
        assert status == 200
        assert json.loads(payload)["state"] == "waits"

    asyncio.run(scenario())


def test_post_with_loopback_missing_or_null_origin(engine):
    """A write from this machine, or with no Origin at all (the runner and
    the chat program send none), is answered. ``null`` is not loopback."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        _, first = _card_token(engine, built)
        _, second = _card_token(engine, built)
        _, third = _card_token(engine, built)
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{first}/yes", {"version": 1},
            headers=_host() + _cookie())
        assert status == 200 and json.loads(payload)["state"] == "posted"
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{second}/yes", {"version": 1},
            headers=_host() + _cookie() + [(b"origin", b"http://127.0.0.1:8001")])
        assert status == 200 and json.loads(payload)["state"] == "posted"
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{third}/yes", {"version": 1},
            headers=_host() + _cookie() + [(b"origin", b"null")])
        assert status == 403
        assert json.loads(payload) == {"error": NOT_LOCAL_ORIGIN}
        assert built.store.by_token(third, cards.utcnow()).state == cards.WAITS

    asyncio.run(scenario())


@pytest.mark.parametrize("value,expected", [
    ("http://127.0.0.1:8001", True),
    ("http://127.0.0.1", True),
    ("https://localhost:440", True),
    ("http://[::1]:8001", True),
    ("https://books.example.com", False),
    ("http://10.0.0.5:8001", False),
    ("null", False),
    ("", False),
    ("not a url", False),
])
def test_origin_values(value, expected):
    assert origin_is_loopback(value) is expected


async def _websocket(app, headers) -> list:
    """One websocket handshake against the web program; the messages sent."""
    sent: list = []
    queue = [{"type": "websocket.connect"}]
    scope = {"type": "websocket", "scheme": "ws", "path": "/mcp", "raw_path": b"/mcp",
             "query_string": b"", "headers": headers,
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8001),
             "subprotocols": []}

    async def receive():
        return queue.pop(0) if queue else {"type": "websocket.disconnect", "code": 1000}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


def test_websocket_with_outside_origin_or_forwarded_header_is_closed(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        cookie = f"{OPEN_TOKEN_COOKIE}={TOKEN}".encode()
        for headers in ([(b"host", b"127.0.0.1:8001"), (b"cookie", cookie),
                         (b"origin", OUTSIDE_ORIGIN.encode())],
                        [(b"host", b"127.0.0.1:8001"), (b"cookie", cookie),
                         (b"x-forwarded-for", b"203.0.113.7")]):
            sent = await _websocket(built.app, headers)
            assert sent and sent[0]["type"] == "websocket.close", headers
            assert sent[0]["code"] == 1008, headers

    asyncio.run(scenario())


def test_wrong_token_of_right_length_is_refused(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        _, token = _card_token(engine, built)
        status, headers, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{token}",
            headers=_host() + _cookie(WRONG))
        assert status == 403
        assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}
        assert not [v for k, v in headers if k == b"set-cookie"]
        status, headers, payload = await asgi_full(
            built.app, "GET", "/waiting", headers=_host(),
            query=f"token={WRONG}".encode())
        assert status == 403
        assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}
        assert not [v for k, v in headers if k == b"set-cookie"]

    asyncio.run(scenario())


def test_nasty_token_input_is_refused_not_an_error(engine):
    """Non-ASCII cookie and query values: 403, never a 500."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        _, token = _card_token(engine, built)
        status, _, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{token}",
            headers=_host() + [(b"cookie", "erpclaw_open=é".encode("latin-1"))])
        assert status == 403
        assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}
        status, _, payload = await asgi_full(
            built.app, "GET", "/waiting", headers=_host(),
            query="token=%C3%A9%C3%A9".encode())
        assert status == 403
        assert json.loads(payload) == {"error": OPEN_TOKEN_NEEDED}

    asyncio.run(scenario())


def test_first_load_sets_cookie_and_redirects_without_query(engine):
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        status, headers, _ = await asgi_full(
            built.app, "GET", "/waiting", headers=_host(),
            query=f"token={TOKEN}".encode())
        assert status == 302
        location = next(v.decode() for k, v in headers if k == b"location")
        assert location == "/waiting"
        assert "?" not in location and TOKEN not in location
        set_cookies = [v.decode() for k, v in headers if k == b"set-cookie"]
        assert len(set_cookies) == 1
        assert f"{OPEN_TOKEN_COOKIE}={TOKEN}" in set_cookies[0]
        assert "httponly" in set_cookies[0].lower()
        assert "samesite=strict" in set_cookies[0].lower()
        # The cookie opens the page from now on.
        status, _, payload = await asgi_full(
            built.app, "GET", "/waiting", headers=_host() + _cookie())
        assert status == 200
        assert "Waiting for your OK" in payload.decode()
        status, _, payload = await asgi_full(
            built.app, "GET", "/api/waiting", headers=_host() + _cookie())
        assert status == 200
        assert set(json.loads(payload)) == {"mine", "others", "done"}

    asyncio.run(scenario())


def test_token_file_is_0600_and_roundtrips(tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_BOOKS_STATE_DIR", str(tmp_path))
    path = open_token_file(8001)
    assert path == tmp_path / "open-token-8001"
    assert open_token_file(8002).name == "open-token-8002"
    first, second = mint_open_token(), mint_open_token()
    assert first != second
    assert len(first) == 43
    write_open_token(path, first)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text().strip() == first
    assert read_open_token(path) == first
    write_open_token(path, second)  # a new start overwrites
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_open_token(path) == second
    assert open_token_for_url("http://127.0.0.1:8001") == second
    assert open_token_for_url("http://127.0.0.1:9") is None
    assert open_token_for_url("not a url") is None
    assert read_open_token(tmp_path / "missing") is None


def test_token_file_replaces_a_wide_file_and_a_link(tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_BOOKS_STATE_DIR", str(tmp_path))
    path = open_token_file(8001)
    path.write_text("stale\n")
    path.chmod(0o644)
    token = mint_open_token()
    write_open_token(path, token)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_open_token(path) == token

    target = tmp_path / "keep-me.txt"
    target.write_text("keep me\n")
    path.unlink()
    path.symlink_to(target)
    write_open_token(path, token)
    assert target.read_text() == "keep me\n"
    assert not path.is_symlink()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_open_token(path) == token
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_new_token_refuses_the_old_one(engine):
    """A new start makes a new token: the server answers the new cookie
    and refuses the old one."""
    async def scenario():
        owner = door.person(engine)
        old, new = "a" * 43, "b" * 43
        built = build_open(engine, owner, open_token=old)
        _, token = _card_token(engine, built)
        status, _, _ = await asgi_full(
            built.app, "GET", f"/api/cards/{token}",
            headers=_host() + _cookie(old))
        assert status == 200
        restarted = build_open(engine, owner, open_token=new)
        # The card store is per start; prepare a card on the new one.
        _, fresh = _card_token(engine, restarted)
        status, _, _ = await asgi_full(
            restarted.app, "GET", f"/api/cards/{fresh}",
            headers=_host() + _cookie(old))
        assert status == 403
        status, _, payload = await asgi_full(
            restarted.app, "GET", f"/api/cards/{fresh}",
            headers=_host() + _cookie(new))
        assert status == 200
        assert json.loads(payload)["state"] == "waits"

    asyncio.run(scenario())


def _start_env(monkeypatch, tmp_path, port: int = 8123):
    monkeypatch.setenv("ERPCLAW_BOOKS_LISTEN", f"127.0.0.1:{port}")
    monkeypatch.setenv("ERPCLAW_BOOKS_PUBLIC_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("ERPCLAW_BOOKS_OPEN_PAGE", "1")
    monkeypatch.setenv("ERPCLAW_BOOKS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("ERPCLAW_BOOKS_TOOLS", raising=False)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", "postgresql://localhost:5432/books_test")


def test_prepare_mints_and_writes_a_new_token_for_each_start(engine, tmp_path, monkeypatch):
    from erpclaw_books_server import app as app_mod

    _start_env(monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    first = app_mod.prepare(for_start=True)
    token1 = first.settings.open_token
    assert token1 and len(token1) == 43
    path = tmp_path / "open-token-8123"
    assert read_open_token(path) == token1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    second = app_mod.prepare(for_start=True)
    assert second.settings.open_token != token1
    assert read_open_token(path) == second.settings.open_token


def test_main_prints_the_start_line_with_the_token(engine, tmp_path, monkeypatch, capsys):
    from erpclaw_books_server import app as app_mod

    _start_env(monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(app_mod.uvicorn, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert app_mod.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Open page: http://127.0.0.1:8123/waiting?token=")
    printed = out.strip().split("?token=")[1]
    assert len(printed) == 43
    assert read_open_token(tmp_path / "open-token-8123") == printed


def test_check_prints_no_token_and_writes_no_file(engine, tmp_path, monkeypatch, capsys):
    from erpclaw_books_server import app as app_mod

    _start_env(monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *args, **kwargs: engine)
    assert app_mod.main(["--check"]) == 0
    out = capsys.readouterr().out
    assert "token=" not in out and "Open page" not in out
    assert list(tmp_path.glob("open-token-*")) == []


def test_open_approval_record_says_open_mode(engine):
    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, open_token=TOKEN)
        card_id, token = _card_token(engine, built)
        status, _, payload = await asgi_full(
            built.app, "GET", f"/api/cards/{token}", headers=_host() + _cookie())
        assert status == 200
        version = json.loads(payload)["version"]
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{token}/yes", {"version": version},
            headers=_host() + _cookie())
        assert status == 200
        answered = json.loads(payload)
        assert answered["state"] == "posted"
        assert answered["approved_by"] == "owner"
        assert answered["prepared_by"] == "owner"
        rows = _audit_rows(engine, card_id)
        assert len(rows) == 1
        assert rows[0].action == "commit:create_invoice"
        assert rows[0].actor == "owner"
        with engine.connect() as conn:
            approved_by = conn.execute(select(m.approval.c.approved_by).where(
                m.approval.c.id == card_id)).scalar_one()
        assert approved_by == owner["id"]

    asyncio.run(scenario())


def test_failed_open_approval_leaves_no_record(engine):
    async def scenario():
        owner = door.person(engine)
        card = door.act(engine, "create_invoice", dict(INVOICE), owner)
        assert card["kind"] == "card"
        out = door.approve(engine, card["card_id"], "wrong", owner, open_mode=True)
        assert out["kind"] == "refusal"
        assert _audit_rows(engine, card["card_id"]) == []
        # Through the page: the owner lost the approve right, so the Yes
        # refuses and records nothing.
        built = build_open(engine, owner, open_token=TOKEN)
        card_id, token = _card_token(engine, built)
        with engine.begin() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
            administration.revoke(conn, "owner", ["approve", "post"], cid)
        status, _, payload = await asgi_full(
            built.app, "POST", f"/api/cards/{token}/yes", {"version": 1},
            headers=_host() + _cookie())
        assert status == 200
        assert json.loads(payload)["state"] == "refused"
        assert _audit_rows(engine, card_id) == []

    asyncio.run(scenario())


def test_health_and_tool_server_need_no_open_token(engine):
    """The carve-outs: the runner's liveness check and the tool server,
    which has its own per-person token that the chat program sends."""
    async def scenario():
        built = build_open(engine, door.person(engine), open_token=TOKEN)
        status, _, payload = await asgi_full(built.app, "GET", "/health", headers=_host())
        assert (status, json.loads(payload)) == (200, {"ok": True})
        status, _, _ = await asgi_full(
            built.app, "POST", "/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "made-up-client", "version": "1"}}},
            headers=_host())
        assert status == 401

    asyncio.run(scenario())


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_served_first_load_redirects_and_logs_no_token(engine):
    """The server on a real loopback port, as the runner starts it: the
    first load with the token answers a redirect to the path without the
    query and sets the cookie; the token is in no log line, the access
    log included. A proxy-style request without the token gets 403."""
    import uvicorn

    from erpclaw_books_server.app import build_app

    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    settings = make_settings(listen=f"127.0.0.1:{port}", port=port,
                             public_url=url, open_token=TOKEN)
    owner = door.person(engine)
    built = build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
    server = uvicorn.Server(uvicorn.Config(built.app, host="127.0.0.1", port=port))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        lines: list[str] = []

        class _Sink(logging.Handler):
            def emit(self, record):
                lines.append(self.format(record))

        access = logging.getLogger("uvicorn.access")
        sink = _Sink()
        access.addHandler(sink)
        access.setLevel(logging.INFO)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", f"/waiting?token={TOKEN}")
            first = conn.getresponse()
            first.read()
            assert first.status == 302
            assert first.getheader("Location") == "/waiting"
            set_cookie = first.getheader("Set-Cookie")
            assert f"{OPEN_TOKEN_COOKIE}={TOKEN}" in set_cookie
            assert "httponly" in set_cookie.lower()
            assert "samesite=strict" in set_cookie.lower()
            conn.request("GET", "/waiting",
                         headers={"Cookie": f"{OPEN_TOKEN_COOKIE}={TOKEN}"})
            second = conn.getresponse()
            second.read()
            assert second.status == 200
            conn.request("GET", "/waiting")
            third = conn.getresponse()
            third.read()
            assert third.status == 403
        finally:
            access.removeHandler(sink)
    finally:
        server.should_exit = True
        thread.join(15)
    assert any("/waiting" in line for line in lines), "the access log was off"
    assert all(TOKEN not in line for line in lines)
    assert all("token=" not in line for line in lines)
