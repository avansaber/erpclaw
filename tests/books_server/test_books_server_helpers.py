"""Shared helpers for the books-server tests. This module holds no tests."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path


from tests.support.books import changed, new_ledger_lines, picture  # noqa: E402,F401
from sqlalchemy import select  # noqa: E402

from erpclaw_books_server import cards as cards_mod  # noqa: E402
from erpclaw_books_server import tools as tools_mod  # noqa: E402
from erpclaw_books_server.app import build_app  # noqa: E402
from erpclaw_books_server.settings import Settings  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.db import make_engine  # noqa: E402
from mcp.types import ElicitResult  # noqa: E402
from conftest import PG_URL

INVOICE = {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": "2"}]}


def meta(session_id: str) -> dict:
    return {"ai.opencode/sessionID": session_id}


def conv_id(session_id: str) -> str:
    return tools_mod.conversation_id_from_meta(meta(session_id))


OPEN_TOKEN = "5" * 43


def make_settings(**overrides) -> Settings:
    values = {"listen": "127.0.0.1:8001", "host": "127.0.0.1", "port": 8001,
              "public_url": "http://127.0.0.1:8001", "tools": None,
              "link_request": "auto", "open_page": True, "open_token": OPEN_TOKEN}
    values.update(overrides)
    return Settings(**values)


def build_open(engine, person, **overrides):
    """The server on open books, with a fixed person and the open page."""
    from erpclaw_core.approvals import VALID_FOR

    validity = overrides.pop("valid_for", VALID_FOR)
    settings = make_settings(**overrides.pop("settings_kwargs", {}), **overrides)
    return build_app(engine, settings=settings, person_resolver=lambda ctx: person,
                     valid_for=validity)


@contextlib.contextmanager
def pictures():
    """A separate engine on the same trial database, for book pictures."""
    engine = make_engine(PG_URL)
    try:
        yield engine
    finally:
        engine.dispose()


async def asgi_full(app, method: str, path: str, body: dict | None = None, *,
                  headers: list | None = None, query: bytes = b"") -> tuple[int, list, bytes]:
    """Call the web program object like an HTTP client would, with extra
    request headers and a query string. Returns the status, the response
    headers and the payload. For the open-mode token tests."""
    messages: list = []
    raw = b"" if body is None else json.dumps(body).encode()
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query,
             "headers": [(b"content-type", b"application/json"),
                         (b"content-length", str(len(raw)).encode()),
                         *([(b"cookie", f"erpclaw_open={OPEN_TOKEN}".encode())] if not any(k == b"cookie" for k, _ in headers or []) else []),
                         *(headers or [])],
             "client": ("testclient", 50000), "server": ("testserver", 80)}

    async def receive():
        nonlocal raw
        chunk, raw = raw, b""
        return {"type": "http.request", "body": chunk, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = next(item["status"] for item in messages if item["type"] == "http.response.start")
    answered = next(item.get("headers", []) for item in messages
                    if item["type"] == "http.response.start")
    payload = b"".join(item.get("body", b"") for item in messages
                       if item["type"] == "http.response.body")
    return status, list(answered), payload


async def asgi(app, method: str, path: str, body: dict | None = None) -> tuple[int, bytes]:
    """Call the web program object like an HTTP client would."""
    status, _, payload = await asgi_full(app, method, path, body)
    return status, payload


async def asgi_json(app, method: str, path: str, body: dict | None = None):
    status, payload = await asgi(app, method, path, body)
    return status, json.loads(payload.decode())


class Elicitation:
    """An elicitation callback that records each request and answers one way."""

    def __init__(self, action: str = "accept"):
        self.action = action
        self.requests: list = []

    async def __call__(self, ctx, params):
        self.requests.append(params)
        return ElicitResult(action=self.action)


class Notes:
    """A message handler that records each server notification."""

    def __init__(self):
        self.items: list = []

    async def __call__(self, message):
        self.items.append(message)


async def wait_for(predicate, timeout: float = 10.0, step: float = 0.02):
    """Poll until predicate holds; raise the last state on timeout."""
    import time

    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("waited too long")
        await asyncio.sleep(step)


def newest_card(built, session_id: str):
    return built.store.newest_for(conv_id(session_id), cards_mod.utcnow())


def latest_approval(pic_engine):
    """The newest approval row's id and digest, straight from the books."""
    with pic_engine.connect() as conn:
        row = conn.execute(select(m.approval.c.id, m.approval.c.digest).order_by(
            m.approval.c.created_at.desc(), m.approval.c.id.desc())).first()
    return (row[0], row[1]) if row else (None, None)


def approval_status(pic_engine, card_id):
    """An approval row's status, straight from the books."""
    with pic_engine.connect() as conn:
        return conn.execute(select(m.approval.c.status).where(
            m.approval.c.id == card_id)).scalar_one()


def tool_payload(result) -> dict:
    assert result.is_error is False
    assert len(result.content) == 1 and result.content[0].type == "text"
    return json.loads(result.content[0].text)
