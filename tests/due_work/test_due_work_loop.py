"""The first start after the set hour: a loop that starts late runs the tick at once, then sleeps until
the next set hour; a loop that starts early sleeps first. Each tick records its company day.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_reminders"))
from test_books_server_helpers import build_open  # noqa: E402
from test_due_work import _both_due  # noqa: E402
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner  # noqa: E402

from erpclaw_books_server import due_work  # noqa: E402

DAY = "2026-12-04"


def test_start_past_the_hour_runs_the_tick_at_once(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=8)
    state = due_work.DueWorkState()
    delays: list = []
    sent: list = []

    async def sleep(delay):
        delays.append(delay)

    async def notify(message, url):
        sent.append((message, url))

    asyncio.run(due_work.run_daily_loop(
        engine, built.settings, state, notify=notify, sleep=sleep,
        now_fn=lambda: datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc), once=True))
    assert state.ran_on == date(2026, 12, 4)
    assert delays == [23 * 3600.0]
    assert len(sent) == 1 and sent[0][1] == "http://127.0.0.1:8001/waiting"


def test_start_before_the_hour_sleeps_first(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=8)
    state = due_work.DueWorkState()
    delays: list = []
    sent: list = []

    async def sleep(delay):
        delays.append(delay)

    async def notify(message, url):
        sent.append((message, url))

    asyncio.run(due_work.run_daily_loop(
        engine, built.settings, state, notify=notify, sleep=sleep,
        now_fn=lambda: datetime(2026, 12, 4, 7, 30, tzinfo=timezone.utc), once=True))
    assert delays == [1800.0]
    assert state.ran_on == date(2026, 12, 4)
    assert len(sent) == 1


def test_tick_without_due_work_still_records_its_day(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    built = build_open(engine, owner, due_hour=8)
    state = due_work.DueWorkState()
    delays: list = []
    sent: list = []

    async def sleep(delay):
        delays.append(delay)

    async def notify(message, url):
        sent.append((message, url))

    asyncio.run(due_work.run_daily_loop(
        engine, built.settings, state, notify=notify, sleep=sleep,
        now_fn=lambda: datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc), once=True))
    assert state.ran_on == date(2026, 12, 4)
    assert state.notified_date is None
    assert delays == [23 * 3600.0]
    assert sent == []


def test_start_past_the_hour_on_a_day_with_a_tick_sleeps(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=8)
    state = due_work.DueWorkState()
    state.ran_on = date(2026, 12, 4)
    state.notified_date = date(2026, 12, 4)
    delays: list = []
    sent: list = []

    async def sleep(delay):
        delays.append(delay)

    async def notify(message, url):
        sent.append((message, url))

    asyncio.run(due_work.run_daily_loop(
        engine, built.settings, state, notify=notify, sleep=sleep,
        now_fn=lambda: datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc), once=True))
    assert delays == [23 * 3600.0]
    assert sent == []
