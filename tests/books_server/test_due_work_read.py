"""The JSON read of the due-work line.

``GET /api/due-work`` answers the waiting page's line, word for word, and
whether anything is due, from the same function the waiting page calls; the
line is null before the set hour, with nothing due, or on any failure. It keeps the open-mode and sign-in
rules of ``GET /api/waiting``: in the open mode the token cookie lets it
through, otherwise a signed-in session is needed.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_reminders"))

from erpclaw_books_server import due_work  # noqa: E402
from erpclaw_books_server.page import OPEN_TOKEN_NEEDED  # noqa: E402
from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE  # noqa: E402
from test_books_server_helpers import build_open  # noqa: E402
from test_due_work import DAY, _both_due, _call, _sign_in  # noqa: E402
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner  # noqa: E402

LINE = "3 recurring invoices and 1 payment reminder are due today."


def test_read_matches_waiting_page_line(engine, monkeypatch):
    """Signed in, past the hour, with due work: the read answers the
    waiting page's line, word for word."""
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, open_page=False, due_hour=0)

    async def scenario():
        cookies = await _sign_in(built.app, engine, "owner")
        status, _, _, payload = await _call(
            built.app, "GET", "/api/due-work", cookies=cookies)
        assert status == 200, payload.decode()
        read = json.loads(payload.decode())
        assert read == {"line": LINE, "due": True}
        status, _, _, payload = await _call(
            built.app, "GET", "/waiting", cookies=cookies)
        assert status == 200, payload.decode()
        return read, payload.decode()

    read, page = asyncio.run(scenario())
    assert read["line"] in page
    assert due_work.current_page_line(engine, built.settings) == read["line"]


def test_read_before_the_hour_is_null(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    # the pinned test clock is midnight, before hour 8
    built = build_open(engine, owner, open_page=False, due_hour=8)

    async def scenario():
        cookies = await _sign_in(built.app, engine, "owner")
        return await _call(built.app, "GET", "/api/due-work", cookies=cookies)

    status, _, _, payload = asyncio.run(scenario())
    assert status == 200, payload.decode()
    assert json.loads(payload.decode()) == {"line": None, "due": False}


def test_read_with_nothing_due_is_null(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    built = build_open(engine, owner, open_page=False, due_hour=0)

    async def scenario():
        cookies = await _sign_in(built.app, engine, "owner")
        return await _call(built.app, "GET", "/api/due-work", cookies=cookies)

    status, _, _, payload = asyncio.run(scenario())
    assert status == 200, payload.decode()
    assert json.loads(payload.decode()) == {"line": None, "due": False}


def test_read_with_a_failing_line_is_null(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, open_page=False, due_hour=0)

    def boom(*args, **kwargs):
        raise RuntimeError("the line failed")

    monkeypatch.setattr(due_work, "current_notice", boom)

    async def scenario():
        cookies = await _sign_in(built.app, engine, "owner")
        return await _call(built.app, "GET", "/api/due-work", cookies=cookies)

    status, _, _, payload = asyncio.run(scenario())
    assert status == 200, payload.decode()
    assert json.loads(payload.decode()) == {"line": None, "due": False}


def test_read_needs_sign_in(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, open_page=False, due_hour=0)

    async def scenario():
        return await _call(built.app, "GET", "/api/due-work")

    status, _, _, payload = asyncio.run(scenario())
    assert status == 401, payload.decode()
    assert json.loads(payload.decode()) == {"error": "sign_in_needed"}


def test_read_open_mode_token_gate(engine, monkeypatch):
    """Open mode without a token, or with none carried, refuses the read
    with 403; the right token in the cookie lets it through."""
    _both_due(engine, monkeypatch)
    owner = _owner(engine)

    async def scenario():
        missing = build_open(engine, owner, open_token=None)
        status, _, _, payload = await _call(missing.app, "GET", "/api/due-work")
        assert status == 403, payload.decode()
        assert json.loads(payload.decode()) == {"error": OPEN_TOKEN_NEEDED}

        built = build_open(engine, owner, due_hour=0)
        status, _, _, payload = await _call(built.app, "GET", "/api/due-work")
        assert status == 403, payload.decode()
        assert json.loads(payload.decode()) == {"error": OPEN_TOKEN_NEEDED}

        cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}
        status, _, _, payload = await _call(
            built.app, "GET", "/api/due-work", cookies=cookies)
        assert status == 200, payload.decode()
        return json.loads(payload.decode())

    assert asyncio.run(scenario()) == {"line": LINE, "due": True}
