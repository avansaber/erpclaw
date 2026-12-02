"""Guard: a due-work read writes nothing and makes no card; a poll changes only its state tables.

For every declared due-work read of the loaded plugins, read from the declarations, on books with due work:
the page load and the tick write nothing and make no card. With the planted connector: its poll, in the tick
and asked through the door, changes only its state tables; a planted poll that reaches a books table is rolled
back and refused.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "due_work"))
from test_books_server_helpers import make_settings  # noqa: E402
from test_due_work import _approvals, _both_due  # noqa: E402
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner  # noqa: E402
from tests.support.books import changed, picture  # noqa: E402

import service_plugins as sp  # noqa: E402
import due_work_standin as standin  # noqa: E402
from erpclaw_books_server import due_work  # noqa: E402
from erpclaw_core import door  # noqa: E402
from sqlalchemy import select  # noqa: E402

DAY = "2026-12-04"


def _quiet(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    return owner


def _planted_row(engine):
    from erpclaw_core import models as m

    with engine.connect() as conn:
        return conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == "zz_planted_probe")).mappings().first()


def test_declared_reads_write_nothing_and_make_no_card(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    declared = due_work.due_work_services()
    assert declared
    before, approvals_before = picture(engine), _approvals(engine)
    line = due_work.current_page_line(engine, make_settings(due_hour=0))
    assert line == "3 recurring invoices and 1 payment reminder are due today."
    state = due_work.DueWorkState()
    sent: list = []

    async def notify(message, url):
        sent.append((message, url))

    notice = asyncio.run(due_work.run_tick(engine, make_settings(due_hour=0), state, notify=notify))
    assert notice is not None
    assert len(sent) == 1
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert [item["service"] for item in collected["services"]] == [name for name, _ in declared]
    assert changed(before, picture(engine)) == {}
    assert _approvals(engine) == approvals_before


def test_poll_changes_only_its_state_tables(engine, monkeypatch, tmp_path):
    owner = _quiet(engine, monkeypatch)
    replay = standin.write_replies(tmp_path, standin.pages_of(1))
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(replay))
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=20, seconds=60))
        before, approvals_before = picture(engine), _approvals(engine)
        notice = asyncio.run(due_work.run_tick(
            engine, make_settings(due_hour=0), due_work.DueWorkState(),
            notify=None, today=date(2026, 12, 4)))
        assert notice is not None
        staged_after_tick = standin.staged_rows(engine)
        assert staged_after_tick
        answer = door.act(engine, "fetch_probe", {}, owner)
        assert answer["kind"] == "read"
        assert len(standin.staged_rows(engine)) > len(staged_after_tick)
        assert standin.cursor_row(engine) is not None
        assert changed(before, picture(engine)) == {}
        assert _approvals(engine) == approvals_before


def test_planted_poll_reaching_books_tables_is_rolled_back(engine, monkeypatch, tmp_path, caplog):
    owner = _quiet(engine, monkeypatch)
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=20, seconds=60, mode="writes_books"))
        before = picture(engine)
        answer = door.act(engine, "fetch_probe", {}, owner)
        assert answer["kind"] == "refusal"
        assert answer["code"] == "state_only"
        assert answer["text"] == "That check tried to change the books; nothing was saved."
        assert _planted_row(engine) is None
        with caplog.at_level("WARNING", logger="erpclaw_books_server.due_work"):
            notice = asyncio.run(due_work.run_tick(
                engine, make_settings(due_hour=0), due_work.DueWorkState(),
                notify=None, today=date(2026, 12, 4)))
        assert notice is None
        assert _planted_row(engine) is None
        assert "fetchprobe" in caplog.text and "state_only" in caplog.text
        assert changed(before, picture(engine)) == {}
