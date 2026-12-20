"""The connector's poll: the tick runs it before the reads, a read that calls out is left out of the line,
the run's budget and deadline refuse with the cursor saved, and the door answers a poll as a read.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_reminders"))
from test_books_server_helpers import make_settings  # noqa: E402
from test_due_work import _both_due  # noqa: E402
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner  # noqa: E402

import service_plugins as sp  # noqa: E402
import due_work_standin as standin  # noqa: E402
from erpclaw_books_server import due_work  # noqa: E402
from erpclaw_core import door, outside, outside_runs  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402

DAY = "2026-12-04"


def _quiet(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    return owner


def _replay(monkeypatch, tmp_path, pages) -> None:
    replay = standin.write_replies(tmp_path, pages)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(replay))


# --- the run's budget, at the unit level ------------------------------------------------------

def test_closed_run_refuses_every_call():
    with outside_runs.closed():
        assert outside_runs.current() is None
        with pytest.raises(Refusal) as got:
            outside_runs.take("tally", "poll.example")
    assert got.value.code == "outside_closed"
    assert got.value.message.endswith("Nothing was sent.")
    assert outside_runs.current() is None


def test_budget_passes_its_calls_then_refuses():
    with outside_runs.budget("tally", "asked", 20, 60) as info:
        assert (info.kind, info.calls_left) == ("asked", 20)
        for _ in range(20):
            outside_runs.take("tally", "poll.example")
        assert outside_runs.current().calls_left == 0
        with pytest.raises(Refusal) as got:
            outside_runs.take("tally", "poll.example")
    assert got.value.code == "outside_budget"
    assert got.value.message == ("This check used its 20 outside calls for this run; "
                                 "it goes on from here next time. Nothing more was sent.")
    assert outside_runs.current() is None


def test_budget_refuses_another_plugin():
    with outside_runs.budget("tally", "tick", 20, 60):
        with pytest.raises(Refusal) as got:
            outside_runs.take("fetchprobe", "poll.example")
    assert got.value.code == "outside_closed"


def test_budget_refuses_past_the_deadline(monkeypatch):
    clock = standin.FakeClock()
    monkeypatch.setattr(outside_runs, "_clock", clock)
    with outside_runs.budget("tally", "asked", 20, 60) as info:
        assert info.deadline == 1060.0
        outside_runs.take("tally", "poll.example")
        assert outside_runs.current().calls_left == 19
        clock.advance(60.0)
        outside_runs.take("tally", "poll.example")  # at the deadline itself, the call still goes
        clock.advance(0.1)
        with pytest.raises(Refusal) as got:
            outside_runs.take("tally", "poll.example")
    assert got.value.code == "outside_time"
    assert got.value.message == ("This check used its 60 seconds for this run; "
                                 "it goes on from here next time. Nothing more was sent.")


def test_state_only_refuses_when_the_database_does_not_count(monkeypatch):
    from erpclaw_core.plugins import REGISTRY

    class _Result:
        def __init__(self, value):
            self.value = value

        def scalar(self):
            return self.value

        def all(self):
            return []

    class _Conn:
        def __init__(self, counts):
            self.counts = counts

        def execute(self, stmt):
            return _Result(self.counts)

    monkeypatch.setitem(REGISTRY.plugins, "tally", standin.tally_plugin())
    with pytest.raises(Refusal) as got:
        outside_runs.state_only(_Conn("off"), "tally")
    assert got.value.code == "state_only"
    outside_runs.state_only(_Conn("on"), "tally")


# --- the tick runs the poll before the reads ---------------------------------------------------

def test_tick_runs_the_poll_before_the_reads(engine, monkeypatch, tmp_path):
    owner = _quiet(engine, monkeypatch)
    _replay(monkeypatch, tmp_path, standin.pages_of(2))
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=20, seconds=60))
        import asyncio

        state = due_work.DueWorkState()
        notice = asyncio.run(due_work.run_tick(
            engine, make_settings(due_hour=0), state, notify=None, today=date(2026, 12, 4)))
        assert notice["line"] == "4 staged lines are due today."
        assert notice["total"] == 4
        assert [row["staged"] for row in standin.staged_rows(engine)] == [
            "page1-row1", "page1-row2", "page2-row1", "page2-row2"]
        cursor = standin.cursor_row(engine)
        assert cursor["cursor"] == "" and cursor["checked_at"] is not None
    assert owner["name"] == "owner"


def test_read_calling_out_at_a_page_load_is_left_out(engine, monkeypatch, caplog):
    owner = _both_due(engine, monkeypatch)
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=20, seconds=60))
        with caplog.at_level("WARNING", logger="erpclaw_books_server.due_work"):
            line = due_work.current_page_line(engine, make_settings(due_hour=0))
            collected = due_work.collect(engine, date(2026, 12, 4))
    assert line == "3 recurring invoices and 1 payment reminder are due today."
    assert [item["service"] for item in collected["services"]] == [
        "bank_feeds.due_work", "budgets.due_work", "fetchprobe.probe_tally", "fixed_assets.due_work", "maintenance.due_work", "payments.due_work",
        "purchases.due_work", "purchases.reorder_due_work", "sales.back_ordered_lines", "sales.due_work",
        "shop_link.due_work"]
    assert "fetchprobe.probe_live" in caplog.text and "outside_closed" in caplog.text
    assert owner["name"] == "owner"


# --- the budget, the deadline and the door -----------------------------------------------------

def test_spent_budget_saves_the_cursor_and_the_next_run_goes_on(engine, monkeypatch, tmp_path):
    owner = _quiet(engine, monkeypatch)
    _replay(monkeypatch, tmp_path, standin.pages_of(5))
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=2, seconds=60))
        first = door.act(engine, "fetch_probe", {}, owner)
        assert first["kind"] == "read"
        assert first["data"] == {"staged": 4, "cursor": "page3"}
        assert standin.cursor_row(engine)["cursor"] == "page3"
        assert len(standin.staged_rows(engine)) == 4
        second = door.act(engine, "fetch_probe", {}, owner)
        assert second["kind"] == "read"
        assert second["data"] == {"staged": 4, "cursor": "page5"}
        assert standin.cursor_row(engine)["cursor"] == "page5"
        assert len(standin.staged_rows(engine)) == 8
        third = door.act(engine, "fetch_probe", {}, owner)
        assert third["kind"] == "read"
        assert third["data"] == {"staged": 2, "cursor": ""}
        assert len(standin.staged_rows(engine)) == 10
        cursor = standin.cursor_row(engine)
        assert cursor["cursor"] == "" and cursor["checked_at"] is not None


def test_passed_deadline_saves_the_cursor_and_ends(engine, monkeypatch, tmp_path):
    """The deadline runs on a fake clock that moves only inside the slow stand-in's first call, so the
    machine's load cannot change what is staged: the first page is staged, the second call is past the
    deadline, the cursor is saved at page2 and the run ends unfinished."""
    owner = _quiet(engine, monkeypatch)
    _replay(monkeypatch, tmp_path, standin.pages_of(2))
    clock = standin.FakeClock()
    monkeypatch.setattr(outside_runs, "_clock", clock)
    with standin.state_table(engine):
        sp.install(monkeypatch, engine,
                   standin.fetchprobe_plugin(calls=20, seconds=1, mode="slow", clock=clock))
        answer = door.act(engine, "fetch_probe", {}, owner)
        assert clock() == 1001.1  # the first call took the run's second and more; nothing else moved it
        assert answer["kind"] == "read"
        assert answer["data"] == {"staged": 2, "cursor": "page2"}
        assert [row["staged"] for row in standin.staged_rows(engine)] == ["page1-row1", "page1-row2"]
        cursor = standin.cursor_row(engine)
        assert cursor["cursor"] == "page2" and cursor["checked_at"] is None


def test_poll_asked_through_the_door_answers_a_read(engine, monkeypatch, tmp_path):
    owner = _quiet(engine, monkeypatch)
    _replay(monkeypatch, tmp_path, standin.pages_of(1))
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=20, seconds=60))
        answer = door.act(engine, "fetch_probe", {}, owner)
        assert answer["kind"] == "read"
        assert answer["action"] == "fetch_probe"
        assert answer["text"] == "Checked the provider: 2 staged."
        assert answer["data"] == {"staged": 2, "cursor": ""}
        assert answer["amounts"] == []


def test_get_json_outside_every_run_behaves_as_before(engine, monkeypatch, tmp_path):
    _quiet(engine, monkeypatch)
    with standin.state_table(engine):
        sp.register(monkeypatch, standin.fetchprobe_plugin(calls=20, seconds=60))
        assert outside_runs.current() is None
        _replay(monkeypatch, tmp_path, {"live": {"items": [{"id": "a"}], "next": None}})
        with engine.connect() as conn:
            with outside.for_books(conn):
                fetched = outside.get_json("fetchprobe", f"https://{standin.HOST}/v1/live",
                                           replay_key="live")
    assert fetched.host == standin.HOST
    assert fetched.data == {"items": [{"id": "a"}], "next": None}
    assert outside_runs.current() is None
