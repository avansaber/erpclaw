"""The first fetch, the overlap, errors beside data, the door's answer, the refused key, a bound currency."""
from __future__ import annotations

import json
from datetime import date

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from tests.support.books import changed, picture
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


def _first_doc():
    return fr.accounts_doc([fr.provider_account("ACT-1", "Checking", "USD", [
        fr.txn("TXN-1", "2026-11-05", "1200.00", "Opening transfer"),
        fr.txn("TXN-2", "2026-11-06", "-45.50", "Office supplies"),
        fr.txn("TXN-3", "2026-11-07", "-12.00", "Monthly fee"),
        fr.txn("TXN-4", "2026-11-08", "5.00", "Pending tip", pending=True),
        fr.txn("TXN-5", "2026-11-08", "7.00", "Unposted hold", posted_zero=True)])])


def test_first_fetch_makes_connection_and_stages_final_lines(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _first_doc(), tag=LABEL, n=1)
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert answer["kind"] == "read"
    assert answer["data"] == {"connection": LABEL, "staged": 3, "total": "1142.50",
                              "pending": 2, "errors": [], "unbound": ["Checking"], "refused": []}
    assert answer["amounts"] == [{"what": "staged", "of": "Checking", "value": "1142.50",
                                  "currency": "USD"}]
    assert "1,142.50" in answer["text"]
    row = fr.connection_row(engine)
    assert (row["label"], row["state"], row["fetch_day"], row["fetches"],
            row["newest_posted"]) == (LABEL, "active", date(2026, 11, 15), 1, date(2026, 11, 7))
    assert row["last_fetch_at"] is not None
    maps = fr.map_rows(engine)
    assert [(m["provider_account_id"], m["name"], m["currency"], m["bank_account_id"])
            for m in maps] == [("ACT-1", "Checking", "USD", None)]
    staged = fr.staged_rows(engine)
    assert [(s["provider_line_id"], s["line_date"], f"{s['amount']:f}", s["description"],
             s["state"]) for s in staged] == [
        ("TXN-1", date(2026, 11, 5), "1200.00", "Opening transfer", "staged"),
        ("TXN-2", date(2026, 11, 6), "-45.50", "Office supplies", "staged"),
        ("TXN-3", date(2026, 11, 7), "-12.00", "Monthly fee", "staged")]


def test_second_fetch_with_overlap_stages_only_new_ids(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
        [fr.provider_account("ACT-1", "Checking", "USD", [
            fr.txn("TXN-1", "2026-11-05", "1200.00", "Opening transfer"),
            fr.txn("TXN-2", "2026-11-06", "-45.50", "Office supplies")])]), tag=LABEL, n=1)
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
        [fr.provider_account("ACT-1", "Checking", "USD", [
            fr.txn("TXN-2", "2026-11-06", "-45.50", "Office supplies"),
            fr.txn("TXN-3", "2026-11-10", "-20.00", "ATM fee")])]), tag=LABEL, n=2)
    first = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert first["data"]["staged"] == 2
    second = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert second["kind"] == "read"
    assert second["data"]["staged"] == 1
    assert second["data"]["total"] == "-20.00"
    assert second["data"]["pending"] == 0
    assert [s["provider_line_id"] for s in fr.staged_rows(engine)] == ["TXN-1", "TXN-2", "TXN-3"]
    assert fr.connection_row(engine)["newest_posted"] == date(2026, 11, 10)


def test_errors_beside_data(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc(
        [fr.provider_account("ACT-1", "Checking", "USD", [
            fr.txn("TXN-1", "2026-11-05", "100.00", "Some deposit")])],
        errlist=[{"msg": "First Bank is down for maintenance"},
                 {"msg": "2 accounts could not be refreshed"}],
        errors=["a v1 note"]), tag=LABEL, n=1)
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert answer["kind"] == "read"
    assert answer["data"]["staged"] == 1
    assert answer["data"]["total"] == "100.00"
    assert answer["data"]["errors"] == ["First Bank is down for maintenance",
                                        "2 accounts could not be refreshed", "a v1 note"]
    assert "First Bank is down for maintenance" in answer["text"]


def test_fetch_through_door_changes_only_state_tables(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", _first_doc(), tag=LABEL, n=1)
    before = picture(engine)
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert answer["kind"] == "read"
    assert set(changed(before, picture(engine))) == {"feed_connection", "feed_account_map",
                                                     "feed_staged_line"}


@pytest.mark.postgres_only("independent transactions")
def test_401_refuses_key_without_address(books, monkeypatch):
    engine, owner = books
    fr.plant_key(monkeypatch, user="harbor-user", code="harbor-code-7")
    calls = fr.fake_transport(monkeypatch, lambda req: (401, b'{"error": "bad key"}'))
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert answer["kind"] == "refusal"
    assert answer["code"] == "key_refused"
    assert answer["text"] == ("SimpleFIN refused the access address. "
                              "Claim a new one in the ERPClaw app.")
    assert "harbor-user" not in answer["text"] and "harbor-code-7" not in answer["text"]
    assert "bridge.simplefin.org" not in answer["text"]
    assert len(calls) == 1
    assert "harbor-code-7" not in calls[0].url and "harbor-user" not in calls[0].url
    assert dict(calls[0].headers)["Authorization"].startswith("Basic ")
    assert fr.connection_row(engine)["fetches"] == 1


def test_fetch_sends_window_start(books, monkeypatch):
    engine, owner = books
    fr.plant_key(monkeypatch)
    bodies = iter([_first_doc(), fr.accounts_doc([fr.provider_account("ACT-1", "Checking", "USD", [
        fr.txn("TXN-9", "2026-11-10", "-20.00", "ATM fee")])])])
    calls = fr.fake_transport(monkeypatch, lambda req: (200, json.dumps(next(bodies)).encode()))
    door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert len(calls) == 2
    assert f"start-date={fr.unix('2026-08-17')}" in calls[0].url
    assert f"start-date={fr.unix('2026-11-02')}" in calls[1].url


@pytest.mark.parametrize("status,body,code", [
    (500, b"{}", "outside_unavailable"),
    (200, b'{"accounts": "nope"}', "provider_answer_bad"),
    (422, b'{"error": "nope"}', "provider_refused"),
])
@pytest.mark.postgres_only("independent transactions")
def test_failed_call_refuses_and_keeps_count(books, monkeypatch, status, body, code):
    engine, owner = books
    fr.plant_key(monkeypatch)
    fr.fake_transport(monkeypatch, lambda req: (status, body))
    answer = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert answer["kind"] == "refusal"
    assert answer["code"] == code
    assert fr.connection_row(engine)["fetches"] == 1


def test_empty_call_makes_default_connection(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, "bridge.simplefin.org", "GET", "accounts", _first_doc(),
                tag="SimpleFIN", n=1)
    made = door.act(engine, "fetch_bank_lines", {}, owner)
    assert made["data"]["connection"] == "SimpleFIN"
    assert made["data"]["staged"] == 3


def test_bound_account_keeps_its_currency_and_stages_nothing_when_it_changes(books, replay_dir):
    engine, owner = books
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc([
        fr.provider_account("ACT-1", "Checking", "USD", [
            fr.txn("C-1", "2026-11-05", "100.00", "Deposit one")]),
        fr.provider_account("ACT-2", "Savings", "USD", [
            fr.txn("S-1", "2026-11-05", "7.00", "Interest one")])]), tag=LABEL, n=1)
    write_reply(replay_dir, fr.BRIDGE, "GET", "accounts", fr.accounts_doc([
        fr.provider_account("ACT-1", "Checking Plus", "EUR", [
            fr.txn("C-2", "2026-11-12", "-30.00", "Card payment")]),
        fr.provider_account("ACT-2", "Savings Plus", "EUR", [
            fr.txn("S-2", "2026-11-06", "8.00", "Interest two")])]), tag=LABEL, n=2)
    first = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert first["data"]["staged"] == 2
    fr.bind(engine, "ACT-1", fr.add_bank_account(engine, owner))
    before = fr.staged_rows(engine)

    second = door.act(engine, "fetch_bank_lines", {"connection": LABEL}, owner)
    assert second["kind"] == "read"
    assert second["data"] == {"connection": LABEL, "staged": 1, "total": "8.00", "pending": 0,
                              "errors": [], "unbound": ["Savings Plus"],
                              "refused": [{"account": "Checking Plus", "currency": "EUR",
                                           "bank_currency": "USD",
                                           "code": "feed_currency_mismatch"}]}
    assert ("Checking Plus now comes in EUR, but its bank account is in USD; "
            "its lines were not staged.") in second["text"]
    maps = fr.map_rows(engine)
    assert [(row["provider_account_id"], row["name"], row["currency"], row["bank_account_id"] is None)
            for row in maps] == [("ACT-1", "Checking Plus", "USD", False),
                                 ("ACT-2", "Savings Plus", "EUR", True)]
    assert [row["provider_line_id"] for row in fr.staged_rows(engine)] == (
        [row["provider_line_id"] for row in before] + ["S-2"])
    assert fr.connection_row(engine)["newest_posted"] == date(2026, 11, 6)
