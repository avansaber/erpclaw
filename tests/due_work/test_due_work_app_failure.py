"""One app's unexpected error in the daily run stops that app only: its own transaction is rolled back, the
other apps run and are told, and the daily line says which app's daily check failed. A failure of the database
itself, a stop signal and a cancelled task still leave the run.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import InterfaceError, OperationalError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_reminders"))
from test_books_server_helpers import asgi, build_open, make_settings  # noqa: E402
from test_due_work import _both_due  # noqa: E402
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner  # noqa: E402

import service_plugins as sp  # noqa: E402
import due_work_standin as standin  # noqa: E402
from erpclaw_books_server import due_work  # noqa: E402
from erpclaw_core import setup  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402

DAY = "2026-12-04"
NEXT_DAY = "2026-12-05"
DUE = "3 recurring invoices and 1 payment reminder are due today."
FAILED = "The daily check of the Bank feeds app failed and will be tried again the next day."
SECRET = "Harbour Customer 912.50"


def _boom(*args, **kwargs):
    raise TypeError(f"unsupported operand for {SECRET}")


def _break_poll(monkeypatch, run=_boom, read="fetch_bank_lines"):
    monkeypatch.setitem(REGISTRY.contracts, read, dataclasses.replace(REGISTRY.contracts[read], run=run))


def _break_summary(monkeypatch, fn=_boom, name="bank_feeds.due_work"):
    monkeypatch.setitem(REGISTRY.services, name, dataclasses.replace(REGISTRY.services[name], fn=fn))


def _bad_statement(ctx, inp):
    ctx.conn.exec_driver_sql("SELECT * FROM no_such_table_here")


def _tick(engine, built, monkeypatch, day, sent=None):
    async def notify(message, url):
        if sent is not None:
            sent.append(message)

    monkeypatch.setenv("ERPCLAW_TODAY", day)
    return asyncio.run(due_work.run_tick(engine, built.settings, built.due_state, notify=notify,
                                         today=date.fromisoformat(day)))


def _page(built, path="/waiting"):
    async def load():
        return await asgi(built.app, "GET", path)

    status, payload = asyncio.run(load())
    assert status == 200
    return payload.decode()


def _assert_log_names_only_the_app(caplog):
    assert "bank_feeds" in caplog.text and "TypeError" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("break_app", [_break_poll, _break_summary], ids=["poll", "summary"])
def test_one_apps_error_is_told_and_the_others_still_run(engine, monkeypatch, caplog, break_app):
    owner = _both_due(engine, monkeypatch)
    built = build_open(engine, owner, due_hour=0)
    sent: list = []
    with monkeypatch.context() as broken:
        break_app(broken)
        with caplog.at_level(logging.WARNING, logger="erpclaw_books_server.due_work"):
            notice = _tick(engine, built, monkeypatch, DAY, sent)
        assert notice["line"] == f"{DUE} {FAILED}"
        assert notice["total"] == 4
        assert sent == [f"{DUE} {FAILED} Open them to prepare the card."]
        page = _page(built)
        assert f"{DUE} {FAILED}" in page and ">Prepare</button>" in page
        assert json.loads(_page(built, "/api/due-work")) == {"line": f"{DUE} {FAILED}", "due": True}
        assert SECRET not in page
    _assert_log_names_only_the_app(caplog)

    # the next day's good run takes the line away
    notice = _tick(engine, built, monkeypatch, NEXT_DAY, sent)
    assert "failed" not in notice["line"] and "are due today" in notice["line"]
    assert "failed" not in sent[-1]
    assert "daily check" not in _page(built)


def test_summary_that_spoils_its_transaction_stops_that_app_only(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    _break_summary(monkeypatch, _bad_statement)
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert collected["failed"] == ["bank_feeds"]
    assert collected["total"] == 4
    assert [item["service"] for item in collected["services"]] == [
        name for name, _ in due_work.due_work_services() if name != "bank_feeds.due_work"]
    assert due_work.page_line(collected) == f"{DUE} {FAILED}"


def test_failed_poll_is_rolled_back_and_the_next_poll_runs(engine, monkeypatch, tmp_path):
    """Two polls: the first stages its rows and then fails, so none of them stays; the second keeps its own."""
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    replay = standin.write_replies(tmp_path, standin.pages_of(1))
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(replay))
    with standin.state_table(engine):
        sp.install(monkeypatch, engine, standin.fetchprobe_plugin(calls=20, seconds=60))
        good = REGISTRY.contracts["fetch_probe"].run

        def stage_then_fail(ctx, inp):
            good(ctx, inp)
            raise TypeError("after the rows were staged")

        with monkeypatch.context() as broken:
            _break_poll(broken, stage_then_fail, read="fetch_probe")
            built = build_open(engine, owner, due_hour=0)
            notice = _tick(engine, built, monkeypatch, DAY)
            assert standin.staged_rows(engine) == []
            assert notice["line"] == ("The daily check of the Fetchprobe app failed and will be tried again "
                                      "the next day.")

        with monkeypatch.context() as broken:
            _break_poll(broken)
            notice = _tick(engine, built, monkeypatch, DAY)
            assert len(standin.staged_rows(engine)) == 2
            assert notice["line"] == f"2 staged lines are due today. {FAILED}"


def test_failure_with_nothing_due_offers_no_card(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    built = build_open(engine, owner, due_hour=0)
    _break_poll(monkeypatch)
    sent: list = []
    notice = _tick(engine, built, monkeypatch, DAY, sent)
    assert notice["line"] == FAILED and notice["total"] == 0
    assert sent == [FAILED]
    page = _page(built)
    assert FAILED in page
    assert "due-work/prepare" not in page
    assert json.loads(_page(built, "/api/due-work")) == {"line": FAILED, "due": False}


def test_a_switched_off_app_has_no_failure_to_tell(engine, monkeypatch):
    _both_due(engine, monkeypatch)
    from erpclaw_core import models as m

    _break_poll(monkeypatch)
    _break_summary(monkeypatch)
    with engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "bank_feeds").values(
            status="disabled"))
    owner = _owner(engine)
    built = build_open(engine, owner, due_hour=0)
    assert _tick(engine, built, monkeypatch, DAY)["line"] == DUE


def _lost(*args, **kwargs):
    raise OperationalError("SELECT 1", {}, Exception("the server closed the connection"),
                           connection_invalidated=True)


def _no_interface(*args, **kwargs):
    raise InterfaceError("SELECT 1", {}, Exception("the connection is already closed"),
                         connection_invalidated=True)


def _stop(*args, **kwargs):
    raise KeyboardInterrupt


def _cancel(*args, **kwargs):
    raise asyncio.CancelledError


@pytest.mark.parametrize("error,fail", [
    (OperationalError, _lost), (InterfaceError, _no_interface),
    (KeyboardInterrupt, _stop), (asyncio.CancelledError, _cancel)],
    ids=["database", "interface", "stop", "cancel"])
@pytest.mark.parametrize("break_app", [_break_poll, _break_summary], ids=["poll", "summary"])
def test_database_failure_stop_and_cancel_leave_the_run(engine, monkeypatch, break_app, error, fail):
    _both_due(engine, monkeypatch)
    break_app(monkeypatch, fail)
    with pytest.raises(error):
        if break_app is _break_poll:
            due_work._run_polls(engine)
        else:
            due_work.collect(engine, date(2026, 12, 4))


def test_prepare_goes_on_past_one_apps_error(engine, monkeypatch, caplog):
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE

    from test_due_work import _call

    owner = _both_due(engine, monkeypatch)
    built = build_open(engine, owner, due_hour=0)
    _break_poll(monkeypatch, read="list_due_invoices")
    with caplog.at_level(logging.WARNING, logger="erpclaw_books_server.due_work"):
        results = due_work.prepare(engine, owner)
    assert results["make_due_invoices"] == {
        "kind": "refusal", "action": "make_due_invoices", "code": "app_failed",
        "text": "The card of the Sales app could not be prepared. Try again later."}
    assert results["send_due_reminders"]["kind"] == "card"
    assert "TypeError" in caplog.text and SECRET not in caplog.text

    cookies = {OPEN_TOKEN_COOKIE: built.settings.open_token}

    async def press():
        return await _call(built.app, "POST", "/api/due-work/prepare", form={"csrf": ""}, cookies=cookies,
                           accept="text/html")

    status, headers, _, _ = asyncio.run(press())
    assert status == 303
    assert headers["location"] == ["/waiting?answer=not_prepared"]
    code, _, _, page = asyncio.run(_call(built.app, "GET", "/waiting?answer=not_prepared", cookies=cookies))
    assert code == 200 and "Not every card could be prepared. Try again later." in page.decode()


def test_prepare_lets_a_database_failure_leave(engine, monkeypatch):
    owner = _both_due(engine, monkeypatch)
    _break_poll(monkeypatch, _lost, read="list_due_invoices")
    with pytest.raises(OperationalError):
        due_work.prepare(engine, owner)


def _statements(*statements):
    """A poll or read of an app that sends these statements to the database, as written."""

    def run(ctx, inp):
        for statement, *params in statements:
            ctx.conn.exec_driver_sql(statement, *params)

    return run


def _raises(state):
    """A statement the server itself ends with this SQLSTATE, so the driver raises its real class for it."""
    return _statements((f"DO $$ BEGIN RAISE SQLSTATE '{state}'; END $$",))


_ONE_APP = {
    "statement-timeout": _statements(("SET LOCAL statement_timeout = 20",), ("SELECT pg_sleep(5)",)),
    "too-many-columns": _statements(("SELECT " + ", ".join(["1"] * 1700),)),
    "too-many-parameters": _statements(("SELECT " + ", ".join(["%s"] * 66000), tuple(range(66000)))),
    "deadlock": _raises("40P01"),
    "serialization": _raises("40001"),
    "lock-timeout": _raises("55P03"),
}

_WHOLE_RUN = {
    "connection": _raises("08006"),
    "resources": _raises("53200"),
    "system": _raises("58030"),
    "not-accepting": _raises("57P03"),
    "ended-session": _statements(("SELECT pg_terminate_backend(pg_backend_pid())",)),
}


@pytest.mark.postgres_only(reason="real PostgreSQL server and driver errors")
@pytest.mark.parametrize("fail", list(_ONE_APP.values()), ids=list(_ONE_APP))
@pytest.mark.parametrize("break_app", [_break_poll, _break_summary], ids=["poll", "summary"])
def test_a_statement_the_database_refuses_stops_that_app_only(engine, monkeypatch, break_app, fail):
    owner = _both_due(engine, monkeypatch)
    built = build_open(engine, owner, due_hour=0)
    break_app(monkeypatch, fail)
    assert _tick(engine, built, monkeypatch, DAY)["line"] == f"{DUE} {FAILED}"


@pytest.mark.postgres_only(reason="real PostgreSQL server and driver errors")
@pytest.mark.parametrize("fail", list(_WHOLE_RUN.values()), ids=list(_WHOLE_RUN))
@pytest.mark.parametrize("break_app", [_break_poll, _break_summary], ids=["poll", "summary"])
def test_a_server_wide_state_leaves_the_run(engine, monkeypatch, break_app, fail):
    _both_due(engine, monkeypatch)
    break_app(monkeypatch, fail)
    with pytest.raises(OperationalError):
        if break_app is _break_poll:
            due_work._run_polls(engine)
        else:
            due_work.collect(engine, date(2026, 12, 4))


@pytest.mark.postgres_only(reason="real PostgreSQL server and driver errors")
def test_prepare_tells_a_cancelled_statement_as_that_apps_and_goes_on(engine, monkeypatch):
    owner = _both_due(engine, monkeypatch)
    _break_poll(monkeypatch, _ONE_APP["statement-timeout"], read="list_due_invoices")
    results = due_work.prepare(engine, owner)
    assert results["make_due_invoices"]["code"] == "app_failed"
    assert results["send_due_reminders"]["kind"] == "card"


@pytest.mark.postgres_only(reason="a database server that cannot be reached")
def test_prepare_lets_a_database_that_cannot_be_reached_leave(engine, monkeypatch):
    owner = _both_due(engine, monkeypatch)
    gone = create_engine(engine.url.set(host="127.0.0.1", port=1))
    try:
        with pytest.raises(OperationalError):
            due_work.prepare(gone, owner)
    finally:
        gone.dispose()


def _with_code(code):
    """File books' error with this SQLite result code, as the driver reports it."""

    def fail(*args, **kwargs):
        orig = sqlite3.OperationalError("made up")
        orig.sqlite_errorcode = code
        raise OperationalError("SELECT 1", {}, orig)

    return fail


@pytest.mark.parametrize("code", [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_INTERRUPT],
                         ids=["busy", "locked", "interrupted"])
def test_a_lock_or_cancel_on_file_books_stops_that_app_only(engine, monkeypatch, code):
    _both_due(engine, monkeypatch)
    _break_summary(monkeypatch, _with_code(code))
    assert due_work.collect(engine, date(2026, 12, 4))["failed"] == ["bank_feeds"]


@pytest.mark.parametrize("code", [sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_FULL],
                         ids=["io", "cannot-open", "full"])
def test_broken_file_books_leave_the_run(engine, monkeypatch, code):
    _both_due(engine, monkeypatch)
    _break_summary(monkeypatch, _with_code(code))
    with pytest.raises(OperationalError):
        due_work.collect(engine, date(2026, 12, 4))


@pytest.mark.postgres_only(reason="needs a second company in the same books; SQLite books hold one company")
def test_two_companies_are_the_books_refusal_not_an_apps_failure(engine, monkeypatch):
    """With two companies the run names no company and ends with the books' refusal: no app is said to have
    failed, and nothing is told."""
    owner = _both_due(engine, monkeypatch)
    setup.create_company(engine, "Harbor Co")
    built = build_open(engine, owner, due_hour=0)
    with pytest.raises(Refusal) as got:
        _tick(engine, built, monkeypatch, DAY)
    assert got.value.code == "company_ambiguous"
    assert due_work.current_page_line(engine, make_settings(due_hour=0)) is None
