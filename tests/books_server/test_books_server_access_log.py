"""The books server writes no page token to its access log.

The access log records each request path (uvicorn writes it), and
the page token sits in the path (``/a/{token}``, ``/api/cards/{token}/...``).
A test reads the access log (asserted on by its own test), so the server keeps
the log and redacts the token to a fixed mark.
"""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time

import uvicorn

from erpclaw_books_server import cards
from erpclaw_books_server.app import build_app
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
from erpclaw_core import door
from test_books_server_helpers import INVOICE, make_settings

OPEN_TOKEN = "7" * 43
MARK = "[redacted]"


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _cookie() -> dict:
    return {"Cookie": f"{OPEN_TOKEN_COOKIE}={OPEN_TOKEN}"}


def test_served_page_tokens_are_redacted_in_access_log(engine):
    """The server on a real loopback port: a real card is read and answered
    through the page routes, and the page token is in no access-log line."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    settings = make_settings(listen=f"127.0.0.1:{port}", port=port,
                             public_url=url, open_token=OPEN_TOKEN)
    owner = door.person(engine)
    built = build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    assert card["kind"] == "card"
    stored = cards.ensure_card(built.store, card, cards.normalize_valid_for(600))
    token = stored.page_token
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
            conn.request("GET", f"/a/{token}", headers=_cookie())
            first = conn.getresponse()
            first.read()
            assert first.status == 200
            conn.request("GET", f"/api/cards/{token}", headers=_cookie())
            second = conn.getresponse()
            shown = json.loads(second.read())
            assert second.status == 200
            conn.request("POST", f"/api/cards/{token}/no",
                         body=json.dumps({"version": shown["version"]}),
                         headers=_cookie() | {"Content-Type": "application/json"})
            third = conn.getresponse()
            answered = json.loads(third.read())
            assert third.status == 200
            assert answered["state"] == "declined"
        finally:
            access.removeHandler(sink)
    finally:
        server.should_exit = True
        thread.join(15)
    assert any("/a/" in line for line in lines), "the access log was off"
    assert any("/api/cards/" in line for line in lines), "the access log was off"
    assert all(token not in line for line in lines)
    assert any(f"/a/{MARK}" in line for line in lines)
    assert any(f"/api/cards/{MARK}" in line for line in lines)
    assert any(f"/api/cards/{MARK}/no" in line for line in lines)


def test_access_log_redacts_token_paths_and_keeps_other_paths(engine):
    """The access logger redacts the token segment of each page route and
    leaves every other path alone."""
    owner = door.person(engine)
    settings = make_settings(open_token=OPEN_TOKEN)
    build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
    token = "t" * 43
    requests = [("GET", f"/a/{token}"),
                ("GET", f"/api/cards/{token}"),
                ("POST", f"/api/cards/{token}/yes"),
                ("GET", "/health"),
                ("GET", "/waiting"),
                ("GET", f"/a/{MARK}")]
    lines: list[str] = []

    class _Sink(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    logger = logging.getLogger("uvicorn.access")
    sink = _Sink()
    logger.addHandler(sink)
    level, propagate = logger.level, logger.propagate
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        for method, path in requests:
            logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", method,
                        path, "1.1", 200)
    finally:
        logger.removeHandler(sink)
        logger.setLevel(level)
        logger.propagate = propagate
    assert len(lines) == len(requests)
    assert all(token not in line for line in lines)
    assert f'"GET /a/{MARK} HTTP/1.1"' in lines[0]
    assert f'"GET /api/cards/{MARK} HTTP/1.1"' in lines[1]
    assert f'"POST /api/cards/{MARK}/yes HTTP/1.1"' in lines[2]
    assert '"GET /health HTTP/1.1"' in lines[3]
    assert '"GET /waiting HTTP/1.1"' in lines[4]
    assert f'"GET /a/{MARK} HTTP/1.1"' in lines[5]
