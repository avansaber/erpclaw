"""The guards of file books: what a poll changed, reads that cannot write, the books file under an update,
a mistyped address, the file mode, and the newer apps' money and unique rules.

Every case builds its own books file in the test's folder, so it runs beside either kind of test database.
"""
from __future__ import annotations

import json
import os
import resource
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from erpclaw_core import backup as bk
from erpclaw_core import admission, books_create, books_update, db, dialect, files, outside_runs
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import load_plugins

from tests.unit.test_sqlite_cli import fake_old_books, file_url, post_journal, ready_books, set_cli_env

PDF = b"%PDF-1.7\n" + b"a receipt to keep\n" * 10

# Another program with the books open: it commits one row, waits, commits a second and reads both back.
OTHER_PROGRAM = """
import sys
from erpclaw_core.db import make_engine
engine = make_engine(sys.argv[1])
def add(code):
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO currency (code, name, minor_units) VALUES (?, ?, 2)", (code, code))
add("QQA")
print("ready", flush=True)
sys.stdin.readline()
add("QQB")
with engine.connect() as conn:
    print(conn.exec_driver_sql("SELECT count(*) FROM currency WHERE code IN ('QQA', 'QQB')").scalar(), flush=True)
sys.stdin.readline()
"""

OPEN_ONCE = """
import sys
from erpclaw_core.db import make_engine
try:
    make_engine(sys.argv[1]).dispose()
except Exception as error:
    print(error)
else:
    print("opened")
"""


def old_books(tmp_path):
    """Books with one posting that an update has work to do on. Returns (url, company id)."""
    engine, url, cid = ready_books(tmp_path)
    post_journal(engine)
    fake_old_books(engine)
    engine.dispose()
    return url, cid


def currencies(url, *codes):
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            found = conn.exec_driver_sql("SELECT code FROM currency").scalars().all()
        return sorted(set(found) & set(codes))
    finally:
        engine.dispose()


def names(folder):
    """The folder's files, without SQLite's own side files of a books file that is there."""
    return sorted(path.name for path in folder.iterdir() if not path.name.endswith(("-wal", "-shm")))


def mode(path):
    return os.stat(path).st_mode & 0o777


# --- what a poll changed -----------------------------------------------------------------------------------------

CHANGES = {
    "update": "UPDATE account SET name = name",
    "lower_case_update": "update\n account set name = name",
    "update_or_replace": "UPDATE OR REPLACE account SET name = name",
    "update_with_table_expression": "WITH x AS (SELECT 1) UPDATE account SET name = name WHERE 1 IN (SELECT * FROM x)",
    "plugin_record": "UPDATE plugin_install SET version = version",
    "delete": "DELETE FROM currency WHERE code = 'ZWG'",
    "insert": "INSERT INTO currency (code, name, minor_units) VALUES ('QQA', 'q', 2)",
    "insert_returning": "INSERT INTO currency (code, name, minor_units) VALUES ('QQB', 'q', 2) RETURNING code",
    "insert_or_ignore": "INSERT OR IGNORE INTO currency (code, name, minor_units) VALUES ('QQC', 'q', 2)",
    "insert_or_replace": "INSERT OR REPLACE INTO currency (code, name, minor_units) VALUES ('USD', 'q', 2)",
    "replace": "REPLACE INTO currency (code, name, minor_units) VALUES ('USD', 'q', 2)",
    "upsert": "INSERT INTO currency (code, name, minor_units) VALUES ('USD', 'q', 2) "
              "ON CONFLICT (code) DO UPDATE SET name = 'q'",
    "schema": "CREATE TABLE smuggled (id INTEGER)",
}


@pytest.fixture(scope="module")
def poll_books(tmp_path_factory):
    load_plugins()
    engine, _url, _cid = ready_books(tmp_path_factory.mktemp("polls"))
    yield engine
    engine.dispose()


@pytest.mark.parametrize("form", list(CHANGES))
def test_every_form_of_write_is_seen_by_the_poll_guard(poll_books, form):
    with poll_books.connect() as conn:
        baseline = outside_runs.poll_baseline(conn)
        outside_runs.state_only(conn, "bank_feeds", baseline)  # nothing changed yet
        conn.exec_driver_sql(CHANGES[form])
        with pytest.raises(Refusal) as refused:
            outside_runs.state_only(conn, "bank_feeds", baseline)
        assert refused.value.code == "state_only"
        conn.rollback()


def test_a_write_to_the_plugins_own_table_passes_and_a_rolled_back_one_is_forgotten(poll_books):
    with poll_books.connect() as conn:
        baseline = outside_runs.poll_baseline(conn)
        savepoint = conn.begin_nested()
        conn.exec_driver_sql(CHANGES["update"])
        savepoint.rollback()
        conn.exec_driver_sql("UPDATE feed_connection SET label = label")
        outside_runs.state_only(conn, "bank_feeds", baseline)
        conn.rollback()


def test_rows_changed_before_any_counter_stood_refuse(tmp_path):
    load_plugins()
    engine, _url, _cid = ready_books(tmp_path)
    engine.dispose()  # a fresh connection: no counter yet
    with engine.connect() as conn:
        conn.exec_driver_sql(CHANGES["update"])
        with pytest.raises(Refusal):
            outside_runs.state_only(conn, "bank_feeds")
        conn.rollback()
    engine.dispose()


# --- reads cannot write ------------------------------------------------------------------------------------------

def test_a_write_in_a_read_refuses_and_the_next_user_may_write(tmp_path):
    engine, _url, cid = ready_books(tmp_path)
    rename = m.company.update().values(name="HACK")
    with db.read_only(engine) as conn:
        with pytest.raises(OperationalError, match="readonly"):
            conn.execute(rename)
        conn.rollback()
        with dialect.independent_transaction(conn) as own:
            own.exec_driver_sql("INSERT INTO currency (code, name, minor_units) VALUES ('QQA', 'q', 2)")
        with pytest.raises(OperationalError, match="readonly"):
            conn.execute(rename)
        conn.rollback()
        with pytest.raises(ValueError):
            with dialect.independent_transaction(conn) as own:
                own.exec_driver_sql("INSERT INTO currency (code, name, minor_units) VALUES ('QQB', 'q', 2)")
                raise ValueError("the block fails")
    with engine.begin() as conn:  # the same pooled connection
        assert conn.execute(select(m.company.c.name).where(m.company.c.id == cid)).scalar_one() == "Test Co"
        conn.execute(m.company.update().values(name="Renamed"))
        codes = conn.exec_driver_sql("SELECT code FROM currency WHERE code LIKE 'QQ%'").scalars().all()
    assert codes == ["QQA"]
    engine.dispose()


def test_a_spent_count_inside_a_failed_write_is_not_kept(tmp_path):
    engine, _url, _cid = ready_books(tmp_path)
    with pytest.raises(ValueError):
        with engine.begin() as conn:
            with dialect.independent_transaction(conn) as own:
                own.exec_driver_sql("INSERT INTO currency (code, name, minor_units) VALUES ('QQA', 'q', 2)")
            raise ValueError("the fetch fails")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM currency WHERE code = 'QQA'").scalar() == 0
    engine.dispose()


# --- the books file under an update -------------------------------------------------------------------------------

def test_update_refuses_while_another_program_has_the_books_open_and_loses_nothing(tmp_path, monkeypatch, capsys):
    url, _cid = old_books(tmp_path)
    set_cli_env(monkeypatch, url)
    other = subprocess.Popen([sys.executable, "-c", OTHER_PROGRAM, url], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout.readline().strip() == "ready"
        assert books_update.main([]) == 1
        assert dialect.BOOKS_IN_USE_MESSAGE in capsys.readouterr().err
        assert not (tmp_path / "books.db.prev").exists()
        assert list(tmp_path.glob("books-backup-*")) == []
        other.stdin.write("\n")
        other.stdin.flush()
        assert other.stdout.readline().strip() == "2"
    finally:
        other.communicate("\n", timeout=60)
    assert books_update.main([]) == 0
    assert currencies(url, "QQA", "QQB") == ["QQA", "QQB"]


def test_no_other_program_can_open_the_books_while_an_update_holds_them(tmp_path):
    engine, url, _cid = ready_books(tmp_path)
    engine.dispose()
    with dialect.books_held_alone(tmp_path / "books.db"):
        out = subprocess.run([sys.executable, "-c", OPEN_ONCE, url], capture_output=True, text=True,
                             timeout=60).stdout
    assert "opened" not in out and ("busy" in out or "locked" in out)


@pytest.mark.parametrize("left_behind", ["nothing", "an empty file"])
def test_a_stopped_update_is_named_after_a_server_start_and_then_finished(tmp_path, monkeypatch, capsys,
                                                                          left_behind):
    from erpclaw_books_server import app

    engine, url, _cid = ready_books(tmp_path)
    post_journal(engine)
    engine.dispose()
    set_cli_env(monkeypatch, url)
    live = tmp_path / "books.db"
    live.rename(tmp_path / "books.db.prev")  # stopped between the two renames
    if left_behind == "an empty file":
        raw = sqlite3.connect(live)
        raw.execute("PRAGMA journal_mode=WAL")
        raw.close()
    before = names(tmp_path)

    assert app.main(["--check"]) == 2
    assert dialect.UNFINISHED_UPDATE_MESSAGE in capsys.readouterr().out
    assert books_create.main([]) == 1
    assert dialect.UNFINISHED_UPDATE_MESSAGE in capsys.readouterr().err
    assert names(tmp_path) == before

    assert books_update.main([]) == 0
    recovered = make_engine(url)
    with recovered.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM posting")).scalar_one() == 1
    recovered.dispose()
    assert not (tmp_path / "books.db.prev").exists()


@pytest.mark.parametrize("cause, said", [("a full disk", dialect.LOG_NOT_EMPTIED_MESSAGE),
                                         ("a reader", dialect.BOOKS_IN_USE_MESSAGE)], ids=["full_disk", "reader"])
def test_update_refuses_when_the_rebuilt_file_cannot_take_its_log(tmp_path, monkeypatch, capsys, cause, said):
    """The rows of the rebuilt books leave its log with a checked result, or the books stay as they were."""
    url, _cid = old_books(tmp_path)
    set_cli_env(monkeypatch, url)
    live, rebuilt = tmp_path / "books.db", tmp_path / "books.db.rebuild"
    before = live.read_bytes()
    tried, readers = [], []
    if cause == "a full disk":
        empty = dialect.empty_write_ahead_log

        def on_a_full_disk(engine):
            if Path(engine.url.database) != rebuilt:
                return empty(engine)
            tried.append(rebuilt)
            with engine.begin() as conn:  # SQLite may have moved the rows already: one change is left to move
                conn.exec_driver_sql("UPDATE company SET name = name")
            limits = resource.getrlimit(resource.RLIMIT_FSIZE)
            resource.setrlimit(resource.RLIMIT_FSIZE, (4096, limits[1]))  # the file takes one page and no more
            try:
                return empty(engine)
            finally:
                resource.setrlimit(resource.RLIMIT_FSIZE, limits)

        monkeypatch.setattr(dialect, "empty_write_ahead_log", on_a_full_disk)
    else:
        refresh = books_update._refresh_records

        def beside_a_reader(conn, plan):
            tried.append(rebuilt)
            reader = sqlite3.connect(rebuilt)
            readers.append(reader)
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM company").fetchone()
            return refresh(conn, plan)

        monkeypatch.setattr(books_update, "_refresh_records", beside_a_reader)
    try:
        assert books_update.main([]) == 1
    finally:
        for reader in readers:
            reader.close()
    assert tried == [rebuilt]
    shown = capsys.readouterr()
    assert said in shown.err and "up to date" not in shown.out
    assert live.read_bytes() == before
    folders = [path.name for path in tmp_path.glob("books-backup-*")]
    assert len(folders) == 1 and names(tmp_path) == sorted(["books.db", *folders])

    monkeypatch.undo()
    monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / "home"))
    set_cli_env(monkeypatch, url)
    assert books_update.main([]) == 0
    updated = make_engine(url)
    with updated.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA integrity_check").scalar_one() == "ok"
        assert conn.exec_driver_sql("SELECT count(*) FROM posting").scalar_one() == 1
    updated.dispose()


def test_an_update_leaves_attached_files_where_they_are(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("ERPCLAW_HOME", str(home))
    engine, url, _cid = ready_books(tmp_path)
    with engine.begin() as conn:
        stored = files.put(company_ctx(conn), PDF, "application/pdf", ("journal", new_id()))
    fake_old_books(engine)
    engine.dispose()

    def on_disk():
        return {str(path.relative_to(home)): (path.stat().st_ino, path.read_bytes())
                for path in home.rglob("*") if path.is_file()}

    before = on_disk()
    assert any(data == PDF for _inode, data in before.values())
    set_cli_env(monkeypatch, url)
    assert books_update.main([]) == 0
    assert "Books are now up to date" in capsys.readouterr().out
    assert on_disk() == before
    updated = make_engine(url)
    files.check_root(updated)
    with updated.connect() as conn:
        assert files.get(company_ctx(conn), stored) == PDF
    updated.dispose()


# --- a mistyped address ------------------------------------------------------------------------------------------

def test_only_create_makes_a_file_and_the_kept_copy_belongs_to_its_own_books(tmp_path, monkeypatch, capsys):
    from erpclaw_books_server import app

    url, _cid = old_books(tmp_path)
    set_cli_env(monkeypatch, url)
    assert books_update.main([]) == 0
    capsys.readouterr()
    before = names(tmp_path)
    for typed in ("boks.db", "books.sqlite"):
        set_cli_env(monkeypatch, file_url(tmp_path, typed))
        assert app.main(["--check"]) == 2
        assert dialect.NO_BOOKS_MESSAGE in capsys.readouterr().out
        assert books_update.main([]) == 1
        assert dialect.NO_BOOKS_MESSAGE in capsys.readouterr().err
        assert names(tmp_path) == before


def test_an_address_with_a_query_part_refuses(tmp_path, monkeypatch, capsys):
    engine, url, _cid = ready_books(tmp_path)
    engine.dispose()
    before = names(tmp_path)
    for query in ("?mode=ro&uri=true", "?"):
        set_cli_env(monkeypatch, url + query)
        for command in (books_create.main, books_update.main):
            assert command([]) == 1
            assert dialect.SQLITE_FILE_MESSAGE in capsys.readouterr().err
        assert names(tmp_path) == before


def test_file_books_take_no_outside_app(tmp_path, monkeypatch, capsys):
    from erpclaw_books_server import app

    engine, url, _cid = ready_books(tmp_path)
    engine.dispose()
    apps = tmp_path / "apps"
    (apps / "tip-jar" / "1.0").mkdir(parents=True)
    monkeypatch.delenv(admission.APPROVED_APPS_ENV, raising=False)
    set_cli_env(monkeypatch, url)
    before = names(tmp_path)
    assert app.main(["--check", "--apps-dir", str(apps)]) == 2
    assert admission.FILE_BOOKS_WORDS in capsys.readouterr().out
    for command in (books_create.main, books_update.main):
        assert command(["--apps-dir", str(apps)]) == 1
        assert admission.FILE_BOOKS_WORDS in capsys.readouterr().err
    assert admission.run_check_app(tmp_path / "none.whl", backup=tmp_path / "none") == {
        "ok": False, "step": "build", "refusal": admission.FILE_BOOKS_WORDS}
    with pytest.raises(admission.AdmissionRefused, match=admission.FILE_BOOKS_WORDS):
        admission.read_staged_candidate("0" * 32, staged_apps=apps)
    assert names(tmp_path) == before and admission.approved_root() is None

    # A folder named in the environment approves nothing, and a mistyped address makes no file.
    monkeypatch.setenv(admission.APPROVED_APPS_ENV, str(apps))
    set_cli_env(monkeypatch, file_url(tmp_path, "boks.db"))
    assert admission.process_books_approvals() == ((), False)
    assert names(tmp_path) == before
    assert admission.FILE_BOOKS_WORDS in (Path(__file__).resolve().parents[2] / "README.md").read_text()


# --- the file mode -----------------------------------------------------------------------------------------------

def test_new_rebuilt_and_restored_books_are_for_their_owner_only(tmp_path, monkeypatch, capsys):
    previous = os.umask(0o022)
    try:
        engine, url, _cid = ready_books(tmp_path)
        live = tmp_path / "books.db"
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
            for name in ("books.db", "books.db-wal", "books.db-shm"):
                assert mode(tmp_path / name) == 0o600, name
        bk.backup(engine, tmp_path / "b")
        bk.restore(tmp_path / "b", bk.NewSqliteFile(tmp_path / "restored.db"))
        assert mode(tmp_path / "restored.db") == 0o600
        fake_old_books(engine)
        engine.dispose()
        os.chmod(live, 0o644)  # loosened by hand: the update does not keep it loose
        set_cli_env(monkeypatch, url)
        assert books_update.main([]) == 0
        assert mode(live) == 0o600
        assert mode(tmp_path / "books.db.prev") == 0o600
    finally:
        os.umask(previous)


# --- what an update keeps ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("statement, named", [("CREATE TABLE later_things (id INTEGER)", "later_things"),
                                              ("ALTER TABLE company ADD COLUMN later TEXT", "company.later")])
def test_update_refuses_data_it_does_not_know(tmp_path, monkeypatch, capsys, statement, named):
    url, _cid = old_books(tmp_path)
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql(statement)
    engine.dispose()
    set_cli_env(monkeypatch, url)
    assert books_update.main([]) == 1
    assert named in capsys.readouterr().err
    assert not (tmp_path / "books.db.prev").exists()
    assert list(tmp_path.glob("books-backup-*")) == []


def test_the_automatic_backup_holds_rows_and_no_attached_bytes(tmp_path, monkeypatch, capsys):
    url, _cid = old_books(tmp_path)
    set_cli_env(monkeypatch, url)
    assert books_update.main([]) == 0
    folder = next(path for path in tmp_path.glob("books-backup-*") if path.is_dir())
    manifest = json.loads((folder / "MANIFEST.json").read_text())
    assert manifest["files"] == [] and (folder / "tables" / "posting.jsonl").read_text()


def test_file_books_hold_no_database_triggers(tmp_path):
    engine, _url, _cid = ready_books(tmp_path)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM main.sqlite_master WHERE type = 'trigger'").scalar() == 0
    engine.dispose()


# --- money in checks and in the newer apps -----------------------------------------------------------------------

@pytest.mark.parametrize("check, values, holds", [
    ("accepted::numeric = received::numeric - rejected::numeric", ("0.2", "0.3", "0.1"), 1),
    ("accepted::numeric = received::numeric - rejected::numeric", ("0.21", "0.3", "0.1"), 0),
    ("accepted::numeric <= received::numeric", ("12345678901234567.02", "12345678901234567.01", "0"), 0),
    ("accepted::numeric <= received::numeric", ("9.5", "10", "0"), 1),
    ("accepted::numeric > 0", ("0.00", "0", "0"), 0),
])
def test_numeric_checks_compare_decimal_text_exactly(tmp_path, check, values, holds):
    engine = make_engine(file_url(tmp_path), create=True)
    accepted, received, rejected = values
    with engine.connect() as conn:
        found = conn.exec_driver_sql(
            f"SELECT {dialect.sqlite_check_sql(check)} FROM (SELECT ? AS accepted, ? AS received, ? AS rejected)",
            (accepted, received, rejected)).scalar()
    assert found == holds
    engine.dispose()


def test_sums_of_money_are_exact_in_the_newer_apps(tmp_path):
    from sqlalchemy import Column, MetaData, String, Table

    engine = make_engine(file_url(tmp_path), create=True)
    lines = Table("made_up_line", MetaData(), Column("asset", String), Column("amount", String))
    with engine.begin() as conn:
        lines.create(conn)
        conn.execute(lines.insert(), [{"asset": "a", "amount": "0.10"}] * 3
                     + [{"asset": "b", "amount": None}, {"asset": "c", "amount": "99999999999999.99"},
                        {"asset": "c", "amount": "0.02"}])
        rows = dialect.rows_summed_by(conn, select(lines.c.asset).order_by(lines.c.asset), lines.c.asset,
                                      lines.c.amount, "total")
    assert [(row.asset, row.total) for row in rows] == [
        ("a", Decimal("0.30")), ("b", None), ("c", Decimal("100000000000000.01"))]
    engine.dispose()


def test_a_unique_rule_that_reads_nulls_as_equal_holds_on_file_books(tmp_path):
    load_plugins()
    engine, _url, cid = ready_books(tmp_path)
    from erpclaw_budgets.tables import budget

    with engine.begin() as conn:
        ids = conn.execute(select(m.account.c.id).where(m.account.c.company_id == cid).limit(1)).scalar_one()
        year = conn.execute(select(m.fiscal_year.c.id)).scalar_one()
        statement = dialect.insert_on_conflict_do_nothing(
            conn, budget, index_elements=["company_id", "account_id", "fiscal_year_id", "tag_value_id"],
            index_where=~budget.c.archived)
        row = dict(company_id=cid, account_id=ids, fiscal_year_id=year, tag_value_id=None, action="warn")
        first = conn.execute(statement.values(id="1", number="BUD-1", archived=False, **row)
                             .returning(budget.c.id)).scalar_one_or_none()
        again = conn.execute(statement.values(id="2", number="BUD-2", archived=False, **row)
                             .returning(budget.c.id)).scalar_one_or_none()
        conn.execute(budget.update().values(archived=True))
        after_archive = conn.execute(statement.values(id="3", number="BUD-3", archived=False, **row)
                                     .returning(budget.c.id)).scalar_one_or_none()
    assert (first, again, after_archive) == ("1", None, "3")
    engine.dispose()
