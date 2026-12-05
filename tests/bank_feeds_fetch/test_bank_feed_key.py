"""The key test: works, refused, not reached, and its share of the day budget."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from conftest import drop_everything, empty_books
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


def _key(engine, owner, fields):
    return door.act(engine, "test_bank_feed_key", fields, owner)


def test_key_ok_with_balances_only(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
        [fr.balances_account("ACT-1", "Checking", "USD", balance="1200.00")]),
        tag=LABEL, n=1)
    answer = _key(engine, owner, {"connection": LABEL})
    assert answer["kind"] == "read"
    assert answer["data"] == {"version": "connector-key-test-v1", "connectorId": "bank_feeds",
                              "keyName": "simplefin_access_url", "error": None,
                              "checks": [{"permission": "accounts",
                                          "resource": "SimpleFIN accounts", "level": "read",
                                          "result": "ok"}]}
    row = fr.connection_row(engine)
    assert (row["label"], row["fetches"]) == (LABEL, 1)


def test_key_refused_on_401(books, monkeypatch):
    engine, owner = books
    fr.plant_key(monkeypatch)
    calls = fr.fake_transport(monkeypatch, lambda req: (401, b'{"error": "bad key"}'))
    answer = _key(engine, owner, {"connection": LABEL})
    assert answer["kind"] == "read"
    assert answer["text"].startswith("SimpleFIN refused the access address.")
    assert answer["data"]["error"] == "key_refused"
    assert answer["data"]["checks"][0]["result"] == "unknown"
    assert len(calls) == 1
    assert "balances-only=1" in calls[0].url
    assert "start-date" not in calls[0].url
    assert fr.connection_row(engine)["fetches"] == 1


def test_key_unknown_without_answer(books, monkeypatch):
    engine, owner = books
    fr.plant_key(monkeypatch)
    fr.fake_transport(monkeypatch, lambda req: (500, b"{}"))
    answer = _key(engine, owner, {"connection": LABEL})
    assert answer["kind"] == "read"
    assert answer["text"].startswith("SimpleFIN could not be reached")
    assert answer["data"]["error"] == "unreachable"
    assert answer["data"]["checks"][0]["result"] == "unknown"


def test_key_counts_against_day_budget(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
        [fr.balances_account("ACT-1", "Checking", "USD")]), tag=LABEL, n=1)
    for number in range(2, 5):
        write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
            [fr.provider_account("ACT-1", "Checking", "USD", [
                fr.txn(f"TXN-{number}", "2026-11-05", "10.00", "Deposit")])]),
            tag=LABEL, n=number)
    assert _key(engine, owner, {"connection": LABEL})["data"]["checks"][0]["result"] == "ok"
    for _ in range(3):
        fetched = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
        assert fetched["kind"] == "read"
    refused = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "fetch_budget_exceeded"


def test_key_unknown_label_and_disabled(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
        [fr.balances_account("ACT-1", "Checking", "USD")]), tag=LABEL, n=1)
    assert _key(engine, owner, {"connection": LABEL})["kind"] == "read"
    refused = _key(engine, owner, {"connection": "other-feed"})
    assert (refused["kind"], refused["code"]) == ("refusal", "feed_connection_unknown")
    assert LABEL in refused["text"]
    with engine.begin() as conn:
        conn.execute(text("UPDATE feed_connection SET state = 'disabled'"))
    refused = _key(engine, owner, {"connection": LABEL})
    assert (refused["kind"], refused["code"]) == ("refusal", "feed_connection_off")
