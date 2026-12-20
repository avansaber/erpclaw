"""The day budget, the reset, the refused label, and the morning run's one fetch."""
from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import text

from conftest import drop_everything, empty_books
from erpclaw_books_server import due_work
from erpclaw_core import db, door, setup
from tests.support.books import changed, picture
from tests.support.outside_replay import write_reply

import pytest

import fetch_replies as fr

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
from test_books_server_helpers import make_settings  # noqa: E402

LABEL = "harbor-feed"
DAY = date(2026, 11, 15)


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def replay_dir(monkeypatch, tmp_path):
    folder = tmp_path / "replay"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    return folder


def _one_line(number: int, day: str, amount: str) -> dict:
    return fr.accounts_doc([fr.provider_account("ACT-1", "Checking", "USD", [
        fr.txn(f"TXN-{number}", day, amount, f"Deposit {number}")])])


def _five_replies(replay_dir):
    for number, (day, amount) in enumerate(
            [("2026-11-05", "10.00"), ("2026-11-06", "20.00"), ("2026-11-07", "30.00"),
             ("2026-11-08", "40.00"), ("2026-11-09", "50.00")], 1):
        write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _one_line(number, day, amount),
                    tag=LABEL, n=number)


def _fetch(engine, owner, label=LABEL):
    return door.act(engine, "fetch_bank_lines", {"connection": label}, owner)


def _tick(engine, day=DAY):
    return asyncio.run(due_work.run_tick(engine, make_settings(due_hour=0),
                                         due_work.DueWorkState(), notify=None, today=day))


def test_fifth_fetch_refused_and_changes_nothing(books, replay_dir):
    engine, owner = books
    _five_replies(replay_dir)
    for number, amount in enumerate(["10.00", "20.00", "30.00", "40.00"], 1):
        answer = _fetch(engine, owner)
        assert answer["data"] == {"connection": LABEL, "staged": 1, "total": amount,
                                  "pending": 0, "errors": [], "unbound": ["Checking"],
                                  "refused": []}, number
    before = picture(engine)
    refused = _fetch(engine, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "fetch_budget_exceeded"
    assert refused["text"] == (f"{LABEL} has used its 4 fetches for 2026-11-15; "
                               "it can fetch again on 2026-11-16.")
    assert changed(before, picture(engine)) == {}
    row = fr.connection_row(engine)
    assert (row["state"], row["fetches"], row["fetch_day"]) == ("active", 4, DAY)


def test_next_day_fetches_again(books, replay_dir, monkeypatch):
    engine, owner = books
    _five_replies(replay_dir)
    for _ in range(4):
        assert _fetch(engine, owner)["kind"] == "read"
    assert _fetch(engine, owner)["code"] == "fetch_budget_exceeded"
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    engine.dispose()  # the restart clears the pooled connections; the replay count file stays
    answer = _fetch(engine, owner)
    assert answer["kind"] == "read"
    assert answer["data"]["staged"] == 1
    assert answer["data"]["total"] == "50.00"
    assert [s["provider_line_id"] for s in fr.staged_rows(engine)] == [
        "TXN-1", "TXN-2", "TXN-3", "TXN-4", "TXN-5"]
    row = fr.connection_row(engine)
    assert (row["fetch_day"], row["fetches"]) == (date(2026, 11, 16), 1)


def test_unknown_label_refuses_naming_books_connection(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _one_line(1, "2026-11-05", "10.00"),
                tag=LABEL, n=1)
    assert _fetch(engine, owner)["kind"] == "read"
    refused = _fetch(engine, owner, label="other-feed")
    assert refused["kind"] == "refusal"
    assert refused["code"] == "feed_connection_unknown"
    assert LABEL in refused["text"]


def test_disabled_connection_refuses(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _one_line(1, "2026-11-05", "10.00"),
                tag=LABEL, n=1)
    assert _fetch(engine, owner)["kind"] == "read"
    with engine.begin() as conn:
        conn.execute(text("UPDATE feed_connection SET state = 'disabled'"))
    refused = _fetch(engine, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "feed_connection_off"


def test_tick_fetches_once_a_day(books, replay_dir, monkeypatch):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _one_line(1, "2026-11-05", "10.00"),
                tag=LABEL, n=1)
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _one_line(2, "2026-11-06", "20.00"),
                tag=LABEL, n=2)
    assert _fetch(engine, owner)["kind"] == "read"
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    _tick(engine, date(2026, 11, 16))
    assert [s["provider_line_id"] for s in fr.staged_rows(engine)] == ["TXN-1", "TXN-2"]
    row = fr.connection_row(engine)
    assert (row["label"], row["fetch_day"], row["fetches"]) == (LABEL, date(2026, 11, 16), 1)
    _tick(engine, date(2026, 11, 16))
    assert fr.connection_row(engine)["fetches"] == 1
    assert len(fr.staged_rows(engine)) == 2


def test_tick_quiet_without_connection(books, replay_dir):
    engine, owner = books
    _tick(engine)
    assert fr.connection_row(engine) is None
    assert fr.staged_rows(engine) == []


@pytest.mark.postgres_only("roles and grants")
def test_tick_skips_when_person_already_fetched(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _one_line(1, "2026-11-05", "10.00"),
                tag=LABEL, n=1)
    assert _fetch(engine, owner)["kind"] == "read"
    _tick(engine)
    assert fr.connection_row(engine)["fetches"] == 1
    assert len(fr.staged_rows(engine)) == 1
