"""(the access log only): the access log redacts the open-mode
token's query value, not just the card token's path segment.

The server redacts the path segment after ``/a/`` and ``/api/cards/``. A first
load with ``?token=`` reaches the gate, which clears the query from the
scope, so that access line keeps no token. But a request that never
reaches the gate is logged with its query: one refused by the open-mode
middleware (a forwarded header, an outside Origin), or one on a path
without the gate (``/health``, an unknown path). The owner opens the
printed link through a tunnel, gets a 403, and the real token is in the
access line. The filter replaces every ``token=`` query value with
``[redacted]``, wherever it sits in the query.
"""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time

import pytest
import uvicorn

from erpclaw_books_server import cards
from erpclaw_books_server.app import (NOT_DIRECT, NOT_LOCAL_ORIGIN, build_app,
                                      redact_page_tokens)
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE
from erpclaw_core import door
from test_books_server_helpers import INVOICE, make_settings

TOKEN = "9" * 43
MARK = "[redacted]"
OUTSIDE_ORIGIN = "https://books.example.com"


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _queries(token: str) -> list[str]:
    """The token alone, first and last in the query."""
    return [f"?token={token}", f"?token={token}&x=1", f"?x=1&token={token}"]


def test_redact_page_tokens_redacts_every_token_query_value():
    cases = [
        (f"/waiting?token={TOKEN}", f"/waiting?token={MARK}"),
        (f"/waiting?token={TOKEN}&x=1", f"/waiting?token={MARK}&x=1"),
        (f"/waiting?x=1&token={TOKEN}", f"/waiting?x=1&token={MARK}"),
        (f"/waiting?a=1&token={TOKEN}&b=2", f"/waiting?a=1&token={MARK}&b=2"),
        (f"/x?token={TOKEN}&token={TOKEN}", f"/x?token={MARK}&token={MARK}"),
        (f'127.0.0.1:1 - "GET /health?token={TOKEN} HTTP/1.1" 403',
         f'127.0.0.1:1 - "GET /health?token={MARK} HTTP/1.1" 403'),
    ]
    for text, expected in cases:
        assert redact_page_tokens(text) == expected, text
        assert TOKEN not in redact_page_tokens(text)


def test_redact_page_tokens_keeps_lines_without_a_token():
    """Paths and queries without a ``token=`` value pass through alone."""
    texts = ["GET /health",
             "/health",
             "/waiting",
             "/waiting?next=/a",
             "/waiting?mytoken=abc&x=1",
             "/waiting?token2=abc",
             "open_token_needed",
             f"/a/{MARK}",
             f'127.0.0.1:1 - "GET /health HTTP/1.1" 200']
    for text in texts:
        assert redact_page_tokens(text) == text, text


def test_redact_page_tokens_still_redacts_card_path_segments():
    page = "p" * 43
    assert redact_page_tokens(f"/a/{page}") == f"/a/{MARK}"
    assert redact_page_tokens(f"/api/cards/{page}") == f"/api/cards/{MARK}"
    assert redact_page_tokens(f"/api/cards/{page}/yes") == f"/api/cards/{MARK}/yes"
    assert (redact_page_tokens(f"/a/{page}?x=1&token={TOKEN}")
            == f"/a/{MARK}?x=1&token={MARK}")


def test_access_log_redacts_every_token_query_value(engine):
    """Through the real access logger: each ``token=`` query value is
    redacted, wherever it sits in the query; lines without one log as
    today, and a card link's path segment is still replaced."""
    owner = door.person(engine)
    settings = make_settings(open_token=TOKEN)
    build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
    page = "t" * 43
    requests = [("GET", f"/waiting?token={TOKEN}", 403),
                ("GET", f"/health?token={TOKEN}&x=1", 200),
                ("GET", f"/nowhere?x=1&token={TOKEN}", 404),
                ("POST", f"/api/sign-out?a=1&token={TOKEN}&b=2", 403),
                ("GET", "/health", 200),
                ("GET", f"/a/{page}", 200)]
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
        for method, path, status in requests:
            logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", method,
                        path, "1.1", status)
    finally:
        logger.removeHandler(sink)
        logger.setLevel(level)
        logger.propagate = propagate
    assert len(lines) == len(requests)
    assert all(TOKEN not in line for line in lines)
    assert all(page not in line for line in lines)
    assert f'"GET /waiting?token={MARK} HTTP/1.1"' in lines[0]
    assert f'"GET /health?token={MARK}&x=1 HTTP/1.1"' in lines[1]
    assert f'"GET /nowhere?x=1&token={MARK} HTTP/1.1"' in lines[2]
    assert f'"POST /api/sign-out?a=1&token={MARK}&b=2 HTTP/1.1"' in lines[3]
    assert '"GET /health HTTP/1.1"' in lines[4]
    assert f'"GET /a/{MARK} HTTP/1.1"' in lines[5]


@pytest.mark.parametrize("query", _queries(TOKEN))
def test_served_refused_and_ungated_requests_log_no_query_token(engine, query):
    """The server on a real loopback port, with the real open-mode token in
    each query: a request refused by the open-mode middleware (a forwarded
    header, an outside Origin on a write) and a request on a path without
    the gate (``/health``, an unknown path) log no token; each access line
    shows ``token=[redacted]``. A request without a token logs as today,
    and a card link's path segment is still replaced."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    settings = make_settings(listen=f"127.0.0.1:{port}", port=port,
                             public_url=url, open_token=TOKEN)
    owner = door.person(engine)
    built = build_app(engine, settings=settings, person_resolver=lambda ctx: owner)
    card = door.act(engine, "create_invoice", dict(INVOICE), owner)
    assert card["kind"] == "card"
    page = cards.ensure_card(built.store, card, cards.normalize_valid_for(600)).page_token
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
            conn.request("GET", f"/waiting{query}",
                         headers={"X-Forwarded-For": "203.0.113.7"})
            refused = conn.getresponse()
            assert refused.status == 403, query
            assert json.loads(refused.read()) == {"error": NOT_DIRECT}, query
            conn.request("POST", f"/api/sign-out{query}", body="{}",
                         headers={"Origin": OUTSIDE_ORIGIN,
                                  "Content-Type": "application/json"})
            origin = conn.getresponse()
            assert origin.status == 403, query
            assert json.loads(origin.read()) == {"error": NOT_LOCAL_ORIGIN}, query
            conn.request("GET", f"/health{query}")
            health = conn.getresponse()
            assert health.status == 200, query
            assert json.loads(health.read()) == {"ok": True}
            conn.request("GET", f"/nowhere{query}")
            missing = conn.getresponse()
            missing.read()
            assert missing.status == 404, query
            conn.request("GET", "/health")
            plain = conn.getresponse()
            plain.read()
            assert plain.status == 200
            conn.request("GET", f"/a/{page}",
                         headers={"Cookie": f"{OPEN_TOKEN_COOKIE}={TOKEN}"})
            card_page = conn.getresponse()
            card_page.read()
            assert card_page.status == 200
        finally:
            access.removeHandler(sink)
    finally:
        server.should_exit = True
        thread.join(15)
    assert any("/waiting" in line for line in lines), "the access log was off"
    assert all(TOKEN not in line for line in lines)
    assert all(page not in line for line in lines)
    redacted = query.replace(TOKEN, MARK)
    assert any(f'"GET /waiting{redacted} HTTP/1.1"' in line for line in lines)
    assert any(f'"POST /api/sign-out{redacted} HTTP/1.1"' in line for line in lines)
    assert any(f'"GET /health{redacted} HTTP/1.1"' in line for line in lines)
    assert any(f'"GET /nowhere{redacted} HTTP/1.1"' in line for line in lines)
    assert any('"GET /health HTTP/1.1"' in line for line in lines)
    assert any(f'"GET /a/{MARK} HTTP/1.1"' in line for line in lines)
