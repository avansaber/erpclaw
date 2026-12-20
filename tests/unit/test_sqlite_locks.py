"""Locks on SQLite, with PostgreSQL forms unchanged.

Row locks come back plain on SQLite. Advisory locks do nothing there.
A second writer that runs out its busy wait refuses with the busy
words and writes nothing. Money stays Decimal.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.dialects import postgresql, sqlite as sa_sqlite

from erpclaw_core import administration, dialect, feedback, files, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_core.setup import create_own_books, insert_standard_leaves, open_year

POSTING_DAY = date(2026, 3, 5)


def file_url(tmp_path, name="books.db"):
    return "sqlite:///" + str(tmp_path / name)


def ready_books(tmp_path, name="books.db"):
    """Fresh SQLite books, one ready company, 2026 open. Returns (engine, url, company_id)."""
    url = file_url(tmp_path, name)
    engine = make_engine(url, create=True)
    cid = create_own_books(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready"))
    return engine, url, cid


def post_on(conn, amount="10.00", voucher=None):
    ctx = company_ctx(conn)
    bank = ledger.account_by_number(ctx, "1100")["id"]
    sales = ledger.account_by_number(ctx, "4100")["id"]
    return ledger.post(ctx, POSTING_DAY, "journal", voucher or new_id(), [
        ledger.Line(bank, debit=Decimal(amount)),
        ledger.Line(sales, credit=Decimal(amount)),
    ])


def post_journal(engine, amount="10.00"):
    with engine.begin() as conn:
        return post_on(conn, amount)


def posting_count(url):
    raw = sqlite3.connect(url.removeprefix("sqlite:///"))
    try:
        return raw.execute("SELECT COUNT(*) FROM posting").fetchone()[0]
    finally:
        raw.close()


class FakeConn:
    """A recording connection with one dialect name. No server needed."""

    def __init__(self, name):
        self.dialect = SimpleNamespace(name=name)
        self.calls = []

    def execute(self, statement, params=None):
        self.calls.append((str(statement), params))
        return self

    def exec_driver_sql(self, statement):
        self.calls.append((statement, None))


def test_lock_wrappers_plain_on_sqlite_locked_on_postgres():
    """The kept wrappers delegate: plain SQL on SQLite, row locks on PostgreSQL."""
    for name, other in (("sqlite", sa_sqlite.dialect()), ("postgresql", postgresql.dialect())):
        ctx_holder = SimpleNamespace(conn=FakeConn(name))
        locked = ledger._for_update(ctx_holder, select(m.posting_chain_head))
        sql = str(locked.compile(dialect=other, compile_kwargs={"literal_binds": True}))
        shared = ledger._for_share(FakeConn(name), select(m.posting_chain_head))
        shared_sql = str(shared.compile(dialect=other, compile_kwargs={"literal_binds": True}))
        if name == "sqlite":
            assert "FOR UPDATE" not in sql and "FOR SHARE" not in shared_sql
        else:
            assert "FOR UPDATE" in sql and "FOR SHARE" in shared_sql


def test_advisory_helper_noop_on_sqlite_postgres_sql_kept():
    """Advisory locks run today's SQL on PostgreSQL and nothing on SQLite."""
    pg = FakeConn("postgresql")
    dialect.advisory_lock(pg, 42)
    dialect.advisory_lock(pg, 7, 99)
    dialect.read_committed_isolation(pg)
    assert pg.calls[0][1] == {"k": 42} and "pg_advisory_xact_lock(:k)" in pg.calls[0][0]
    assert pg.calls[1][1] == {"c": 99, "k": 7} and "pg_advisory_xact_lock(:c, :k)" in pg.calls[1][0]
    assert pg.calls[2][0] == "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
    lite = FakeConn("sqlite")
    dialect.advisory_lock(lite, 42)
    dialect.advisory_lock(lite, 7, 99)
    dialect.read_committed_isolation(lite)
    assert lite.calls == []


def test_administration_locked_reads_run_on_sqlite(tmp_path):
    """The three routed administration reads run on SQLite.

    Each read locks a row on PostgreSQL. On SQLite each completes. A
    PostgreSQL lock form left behind would fail here at once.
    """
    engine, url, cid = ready_books(tmp_path)
    with engine.begin() as conn:
        owner = administration._locked(conn, "owner")
        assert owner["name"] == "owner"
        token = administration.issue_token(conn, "owner")
        assert isinstance(token, str) and token
        ended = administration.end_sessions(conn, owner["id"], "sign_out", "owner")
        assert ended == 0
        files.lock_bytes(conn, "ab" * 32)  # the file-bytes advisory site: a no-op here
        feedback._lock_switch(company_ctx(conn))  # the feedback advisory site: a no-op here
    with engine.begin() as conn:
        assert administration.set_date_order(conn, cid, "DMY") == "MDY"
        assert administration.set_date_order(conn, cid, "MDY") == "DMY"


def test_busy_second_writer_refuses_with_exact_words_then_rerun_posts(tmp_path):
    """The second writer refuses, writes nothing, then posts.

    The first writer holds its write open. The second waits out a short
    busy timeout and refuses with the exact busy words, as the Refusal
    type the door catches. After the first commits, the rerun posts.
    """
    engine, url, cid = ready_books(tmp_path)
    assert post_journal(engine).seq == 1

    first_engine = make_engine(url, create=True)
    first_tx = first_engine.begin()
    first_conn = first_tx.__enter__()
    try:
        assert post_on(first_conn).seq == 2
        assert posting_count(url) == 1  # the held write is not visible yet

        second_engine = make_engine(url)

        @event.listens_for(second_engine, "connect")
        def _short_wait(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=300")
            finally:
                cursor.close()

        with pytest.raises(Refusal) as caught:
            with second_engine.begin() as conn:
                post_on(conn)
        assert str(caught.value) == dialect.BUSY_MESSAGE
        assert caught.value.code == "books_busy"
        assert caught.value.message == "The books are busy just now. Nothing was changed. Try again."
    finally:
        first_tx.__exit__(None, None, None)
        first_engine.dispose()
    second_engine.dispose()

    assert posting_count(url) == 2  # only the first writer's posting landed
    assert post_journal(engine).seq == 3  # the rerun posts clean
    with engine.begin() as conn:
        assert ledger.verify_chain(conn, cid) is None
        assert ledger.trial_balance_difference(company_ctx(conn)) == 0


def _mint_on(conn, cid):
    """One number from the series row, by plain queries. The numbering
    module converts numbering.next_number itself. This proves the
    lock recipe only."""
    series = m.number_series
    key = (series.c.company_id == cid) & (series.c.series == "JE") & (series.c.fiscal_year == 2026)
    current = conn.execute(select(series.c.next_value).where(key)).scalar_one_or_none()
    if current is None:
        conn.execute(series.insert().values(company_id=cid, series="JE", fiscal_year=2026, next_value=2))
        return 1
    conn.execute(series.update().where(key).values(next_value=current + 1))
    return current


def test_interleaved_postings_and_mints_stay_gapless(tmp_path):
    """Two writers interleave a posting and a mint each.

    The first holds its write open. The second waits on the file lock,
    then runs. No number repeats and the chain stays whole.
    """
    engine, url, cid = ready_books(tmp_path)
    held = threading.Event()
    release = threading.Event()
    results = {}

    def writer(name, hold):
        other = make_engine(url)
        try:
            with other.begin() as conn:
                number = _mint_on(conn, cid)
                posted = post_on(conn)
                results[name] = (number, posted.seq)
                if hold:
                    held.set()
                    release.wait(20)
        except BaseException as exc:  # surfaced in the main thread below
            results[name + "_error"] = exc
            held.set()
        finally:
            other.dispose()

    first = threading.Thread(target=writer, args=("first", True), name="first-writer")
    second = threading.Thread(target=writer, args=("second", False), name="second-writer")
    first.start()
    assert held.wait(20), "first writer never took the write lock"
    second.start()
    time.sleep(0.7)
    assert "second" not in results and "second_error" not in results  # still waiting on the lock
    release.set()
    first.join(20)
    second.join(20)
    assert not first.is_alive() and not second.is_alive()
    assert "first_error" not in results, results.get("first_error")
    assert "second_error" not in results, results.get("second_error")
    assert {results["first"][0], results["second"][0]} == {1, 2}
    assert {results["first"][1], results["second"][1]} == {1, 2}
    with engine.begin() as conn:
        assert ledger.verify_chain(conn, cid) is None
        assert ledger.trial_balance_difference(company_ctx(conn)) == 0
