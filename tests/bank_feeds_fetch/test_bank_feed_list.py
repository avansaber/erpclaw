"""The staged line list with its filters, and the due-work count of bound lines."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text

from conftest import drop_everything, empty_books
from erpclaw_books_server import due_work
from erpclaw_core import db, door, setup
from tests.support.outside_replay import write_reply

import fetch_replies as fr

LABEL = "harbor-feed"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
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


def _fetched(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc([
        fr.provider_account("ACT-1", "Checking", "USD", [
            fr.txn("TXN-1", "2026-11-05", "1200.00", "Opening transfer"),
            fr.txn("TXN-2", "2026-11-06", "-45.50", "Office supplies")]),
        fr.provider_account("ACT-2", "Savings", "USD", [
            fr.txn("TXN-3", "2026-11-07", "50.00", "Interest")])]), tag=LABEL, n=1)
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert answer["kind"] == "read"
    return engine, owner


def _due(engine):
    collected = due_work.collect(engine, date(2026, 11, 15))
    return next(item for item in collected["services"] if item["service"] == "bank_feeds.due_work")


def test_list_shows_newest_first(books, replay_dir):
    engine, owner = _fetched(books, replay_dir)
    answer = door.act(engine, "list_feed_lines", {}, owner)
    assert answer["kind"] == "read"
    assert answer["data"] == {"lines": [
        {"date": "2026-11-07", "amount": "50.00", "description": "Interest",
         "account": "Savings", "bank_account": None, "state": "staged", "statement": None},
        {"date": "2026-11-06", "amount": "-45.50", "description": "Office supplies",
         "account": "Checking", "bank_account": None, "state": "staged", "statement": None},
        {"date": "2026-11-05", "amount": "1200.00", "description": "Opening transfer",
         "account": "Checking", "bank_account": None, "state": "staged", "statement": None}],
        "count": 3}


def test_list_filters_by_state_and_bank_account(books, replay_dir):
    engine, owner = _fetched(books, replay_dir)
    number = fr.add_bank_account(engine, owner)
    fr.bind(engine, "ACT-1", number)
    with engine.begin() as conn:
        conn.execute(text("UPDATE feed_staged_line SET state = 'imported', "
                          "statement_name = 'feed-x-1' WHERE provider_line_id = 'TXN-1'"))
    imported = door.act(engine, "list_feed_lines", {"state": "imported"}, owner)
    assert [line["description"] for line in imported["data"]["lines"]] == ["Opening transfer"]
    assert imported["data"]["count"] == 1
    bound = door.act(engine, "list_feed_lines", {"bank_account": number}, owner)
    assert [line["description"] for line in bound["data"]["lines"]] == ["Office supplies",
                                                                        "Opening transfer"]
    assert {line["bank_account"] for line in bound["data"]["lines"]} == {number}
    staged_bound = door.act(engine, "list_feed_lines",
                            {"state": "staged", "bank_account": number}, owner)
    assert [line["description"] for line in staged_bound["data"]["lines"]] == ["Office supplies"]


def test_list_unknown_bank_account_refuses(books, replay_dir):
    engine, owner = _fetched(books, replay_dir)
    refused = door.act(engine, "list_feed_lines", {"bank_account": "9999"}, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "account_unknown"


def test_due_work_counts_staged_lines_of_bound_accounts(books, replay_dir):
    engine, owner = _fetched(books, replay_dir)
    assert _due(engine) == {"service": "bank_feeds.due_work", "count": 0,
                            "summary": "No bank lines to import."}
    number = fr.add_bank_account(engine, owner)
    fr.bind(engine, "ACT-1", number)
    assert _due(engine) == {"service": "bank_feeds.due_work", "count": 2,
                            "summary": "2 bank lines to import."}
    with engine.begin() as conn:
        conn.execute(text("UPDATE feed_staged_line SET state = 'imported' "
                          "WHERE provider_line_id = 'TXN-1'"))
    assert _due(engine) == {"service": "bank_feeds.due_work", "count": 1,
                            "summary": "1 bank line to import."}
