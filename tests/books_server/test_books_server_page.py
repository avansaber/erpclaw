"""Without the open mode each page route answers 403;
with the open mode but without its conditions the server refuses to start."""
from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import delete

from erpclaw_books_server.app import build_app, main
from erpclaw_books_server.settings import StartupRefused
from erpclaw_core import db, door
from test_books_server_helpers import asgi, build_open, make_settings


def test_page_without_open_mode_answers_403(engine):
    async def scenario():
        import json

        owner = door.person(engine)
        built = build_open(engine, owner, open_page=False)
        messages: list = []
        scope = {"type": "http", "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": "/a/whatever", "raw_path": b"/a/whatever", "query_string": b"",
                 "headers": [(b"content-type", b"application/json"),
                             (b"content-length", b"0")],
                 "client": ("testclient", 50000), "server": ("testserver", 80)}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await built.app(scope, receive, send)
        status = next(item["status"] for item in messages
                      if item["type"] == "http.response.start")
        headers = {}
        for item in messages:
            if item["type"] == "http.response.start":
                for key, value in item.get("headers", []):
                    headers[key.decode().lower()] = value.decode()
        payload = b"".join(item.get("body", b"") for item in messages
                           if item["type"] == "http.response.body")
        assert status == 302
        assert headers.get("location") == "/sign-in"
        text = payload.decode()
        assert "Yes, go ahead" not in text
        assert "card_id" not in text and "digest" not in text
        for method, path, body in [
                ("GET", "/api/cards/whatever", None),
                ("POST", "/api/cards/whatever/yes", None),
                ("POST", "/api/cards/whatever/no", None),
                ("POST", "/api/cards/whatever/change", {"note": "x"})]:
            status, payload = await asgi(built.app, method, path, body)
            assert status == 401, (method, path)
            assert json.loads(payload.decode()) == {"error": "sign_in_needed"}, (method, path)
        status, payload = await asgi(built.app, "GET", "/health")
        assert status == 200 and payload.decode() == '{"ok":true}'

    asyncio.run(scenario())


def _unmark(engine):
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(
            db.owner.c.mark.in_([db.EVAL_MARK, db.DEMO_MARK])))
    assert door.books_marked(engine) is False


def test_open_mode_on_unmarked_books_refuses_to_start(engine, monkeypatch, capsys):
    owner = door.person(engine)
    _unmark(engine)
    with pytest.raises(StartupRefused, match="mark"):
        build_open(engine, owner)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", os.environ["ERPCLAW_PG_TEST_URL"])
    monkeypatch.setenv("ERPCLAW_BOOKS_OPEN_PAGE", "1")
    monkeypatch.delenv("ERPCLAW_TODAY")
    assert main([]) == 2
    assert "mark" in capsys.readouterr().out


def test_open_mode_off_loopback_refuses_to_start(engine, monkeypatch, capsys):
    owner = door.person(engine)
    with pytest.raises(StartupRefused, match="loopback"):
        build_app(engine, settings=make_settings(
            listen="0.0.0.0:8001", host="0.0.0.0", port=8001),
            person_resolver=lambda ctx: owner)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", os.environ["ERPCLAW_PG_TEST_URL"])
    monkeypatch.setenv("ERPCLAW_BOOKS_OPEN_PAGE", "1")
    monkeypatch.setenv("ERPCLAW_BOOKS_LISTEN", "0.0.0.0:8001")
    assert main([]) == 2
    assert "loopback" in capsys.readouterr().out
