"""Stopping the books server on file books, and copying the books by hand as the guide says.

The real server runs on a books file while another program commits a row. After an orderly stop the row is in the
file itself. After any stop, the guide's copy command gives books that hold it.
"""
from __future__ import annotations

import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from erpclaw_books_server import app
from erpclaw_core import files
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.db import make_engine

from tests.support.work_wait import wait_while_working
from tests.unit.test_sqlite_cli import ready_books

GUIDE = Path(__file__).resolve().parents[2] / "README.md"
PDF = b"%PDF-1.7\n" + b"a receipt to keep\n" * 10


def copy_command() -> str:
    """The guide's own command that copies file books by hand."""
    found = re.findall(r"To copy the books by hand, stop the books server first[^\n]*\n\n```\n(.+?)\n```",
                       GUIDE.read_text(encoding="utf-8"), re.S)
    assert len(found) == 1
    return found[0]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def ignores_hangup(pid: int) -> bool:
    """Whether the process has the hang-up signal set to be ignored (bit 0 of SigIgn in /proc/<pid>/status)."""
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("SigIgn:"):
            return bool(int(line.split()[1], 16) & 1)
    raise AssertionError("no SigIgn line")


def start_server(home: Path, url: str, hangup=signal.SIG_DFL) -> subprocess.Popen:
    """The books server on the file, up when its health page answers. It starts with `hangup` for the hang-up
    signal, not with what this run inherited: a run started with nohup ignores it, and so would the server."""
    port = free_port()
    env = {**os.environ, "HOME": str(home.parent), "ERPCLAW_HOME": str(home), "ERPCLAW_DATABASE_URL": url,
           "ERPCLAW_BOOKS_LISTEN": f"127.0.0.1:{port}", "ERPCLAW_BOOKS_PUBLIC_URL": f"http://127.0.0.1:{port}"}
    server = subprocess.Popen([sys.executable, "-m", "erpclaw_books_server.app"], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True,
                              preexec_fn=lambda: signal.signal(signal.SIGHUP, hangup))
    server.health = f"http://127.0.0.1:{port}/health"

    def answers() -> bool:
        try:
            with urllib.request.urlopen(server.health, timeout=2):
                return True
        except OSError:
            return False

    if not wait_while_working(server, answers):
        server.kill()
        raise AssertionError(server.communicate()[0])
    return server


def has_last_row(path: Path) -> bool:
    raw = sqlite3.connect(path)
    try:
        return raw.execute("SELECT count(*) FROM currency WHERE code = 'QQZ'").fetchone() == (1,)
    finally:
        raw.close()


@pytest.mark.parametrize("stop", ["SIGINT", "SIGTERM", "SIGHUP", "SIGKILL"])
def test_the_guides_copy_holds_the_last_row_after_any_stop(tmp_path, monkeypatch, stop):
    home = tmp_path / "erpclaw-books"
    home.mkdir()
    monkeypatch.setenv("ERPCLAW_HOME", str(home))
    engine, url, _cid = ready_books(home)
    engine.dispose()
    live, log = home / "books.db", home / "books.db-wal"
    server = start_server(home, url)
    try:
        engine = make_engine(url)
        with engine.begin() as conn:
            stored = files.put(company_ctx(conn), PDF, "application/pdf", ("journal", new_id()))
            conn.exec_driver_sql("INSERT INTO currency (code, name, minor_units) VALUES ('QQZ', 'last', 2)")
        engine.dispose()
        assert log.stat().st_size > 0  # the server still has the books open: the row is in the log
        server.send_signal(getattr(signal, stop))
        stopped = wait_while_working(server, lambda: server.poll() is not None)
        said = server.communicate(timeout=10)[0] if stopped else ""
    finally:
        server.kill()
        server.wait()
    assert stopped, "the server did not stop after " + stop
    assert app.LOG_KEPT not in said

    if stop == "SIGKILL":
        assert log.stat().st_size > 0  # a stop that was cut short leaves the log
    else:
        assert not log.exists() or log.stat().st_size == 0
        alone = tmp_path / "alone.db"
        alone.write_bytes(live.read_bytes())
        assert has_last_row(alone)

    subprocess.run(["sh", "-c", copy_command()], env={**os.environ, "HOME": str(tmp_path)}, check=True, timeout=60)
    copies = list(tmp_path.glob("erpclaw-books-copy-*"))
    assert len(copies) == 1
    assert has_last_row(copies[0] / "books.db")
    monkeypatch.setenv("ERPCLAW_HOME", str(copies[0]))
    copied = make_engine("sqlite:///" + str(copies[0] / "books.db"))
    files.check_root(copied)
    with copied.connect() as conn:
        assert files.get(company_ctx(conn), stored) == PDF
    copied.dispose()


@pytest.mark.skipif(not Path("/proc/self/status").is_file(), reason="the signal state is read from /proc, which this system lacks")
def test_a_server_started_with_the_hangup_signal_ignored_keeps_ignoring_it(tmp_path, monkeypatch):
    home = tmp_path / "erpclaw-books"
    home.mkdir()
    monkeypatch.setenv("ERPCLAW_HOME", str(home))
    engine, url, _cid = ready_books(home)
    engine.dispose()
    server = start_server(home, url, hangup=signal.SIG_IGN)
    try:
        assert ignores_hangup(server.pid)  # the server did not put its own stop in place of the ignore
        server.send_signal(signal.SIGHUP)
        # An ignored hang-up stops nothing: the wait for an exit ends because the idle server does no work, in
        # one window, and the server is still up and answering.
        began = time.monotonic()
        assert not wait_while_working(server, lambda: server.poll() is not None, window=6.0)
        assert time.monotonic() - began < 30
        assert ignores_hangup(server.pid)
        with urllib.request.urlopen(server.health, timeout=30):
            pass
        server.send_signal(signal.SIGTERM)
        assert wait_while_working(server, lambda: server.poll() is not None)
    finally:
        server.kill()
        server.wait()


def test_a_stop_that_cannot_empty_the_log_says_so_and_keeps_the_rows(tmp_path):
    from erpclaw_core import dialect

    engine, _url, _cid = ready_books(tmp_path)
    reader = sqlite3.connect(tmp_path / "books.db")
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM currency").fetchone()
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO currency (code, name, minor_units) VALUES ('QQZ', 'last', 2)")
    assert dialect.settle_books_file(engine) is False
    reader.close()
    assert has_last_row(tmp_path / "books.db")


def test_a_server_on_postgresql_keeps_the_web_servers_own_stop():
    before = signal.getsignal(signal.SIGHUP)
    engine = create_engine("postgresql+psycopg://nobody@127.0.0.1/none_test")  # never connected
    assert app.stop_options(engine) == {}
    assert signal.getsignal(signal.SIGHUP) is before
