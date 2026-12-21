"""Backup and restore on SQLite files, and between the two kinds of books.

File books restore into equal file books, and books cross between the
editions with exact seed rows. Attachments travel with the books, a backup
of an old revision refuses, and a timestamp at a day boundary keeps its
moment. Money stays Decimal. The tests that cross to PostgreSQL skip where
no server answers.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from erpclaw_core import backfills, backup as bk, backup_reflect, books_update, files, ledger, retention
from erpclaw_core import models as m
from erpclaw_core import restore_upgrade
from erpclaw_core.backup_reflect import backup as reflect_backup
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.db import make_engine
from erpclaw_core.migrate import core_revisions
from erpclaw_core.setup import create_own_books, insert_standard_leaves, open_year

AMOUNT = Decimal("123456789012345.67")  # more digits than a float holds exactly
POSTING_DAY = date(2026, 3, 5)
BOUNDARY = datetime(2026, 1, 1, 0, 30, 0, 123456, tzinfo=timezone(timedelta(hours=5, minutes=30)))
BOUNDARY_UTC = "2025-12-31T19:00:00.123456Z"  # the same moment, in UTC, on the day boundary
PDF = b"%PDF-1.7\n" + b"an invoice to move\n" * 10
REFUSAL = "This backup cannot be restored into these books. Nothing was changed."


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """This test's file-store home. The books files live beside it."""
    monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def file_url(path: Path) -> str:
    return "sqlite:///" + str(path)


def ready_books(path: Path):
    """Fresh SQLite books at `path`: one ready company, 2026 open. Returns (engine, company_id)."""
    engine = make_engine(file_url(path), create=True)
    cid = create_own_books(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1, status="ready"))
    return engine, cid


def post_journal(engine, amount: Decimal, day: date = POSTING_DAY):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        return ledger.post(ctx, day, "journal", new_id(), [
            ledger.Line(bank, debit=amount),
            ledger.Line(sales, credit=amount),
        ])


def story_books(path: Path):
    """Ready books with one exact posting and one boundary timestamp."""
    engine, cid = ready_books(path)
    post_journal(engine, AMOUNT)
    with engine.begin() as conn:
        conn.execute(update(m.company).where(m.company.c.id == cid).values(created_at=BOUNDARY))
    return engine, cid


def rewrite_table(backup_path: Path, table: str, fn) -> None:
    """Edit one table file and recompute its manifest entry, as a careful forger would."""
    f = backup_path / "tables" / f"{table}.jsonl"
    lines = fn(f.read_text().splitlines())
    f.write_text("\n".join(lines) + ("\n" if lines else ""))
    man = json.loads((backup_path / "MANIFEST.json").read_text())
    man["tables"][table] = {**man["tables"][table], "rows": len(lines), "sha256": bk._sha(lines)}
    (backup_path / "MANIFEST.json").write_text(json.dumps(man))


def no_leftovers(folder: Path) -> None:
    assert list(folder.glob("*.restore-*")) == []


def test_sqlite_same_edition_restore_is_equal(tmp_path):
    """File books restore into equal file books. The boundary timestamp keeps its UTC moment."""
    engine, cid = story_books(tmp_path / "books.db")
    bk.backup(engine, tmp_path / "b")
    line = next(json.loads(x) for x in (tmp_path / "b" / "tables" / "company.jsonl").read_text().splitlines()
                if json.loads(x)["name"] == "Test Co")
    assert line["created_at"] == BOUNDARY_UTC

    target = bk.NewSqliteFile(tmp_path / "restored.db")
    result = bk.restore(tmp_path / "b", target)
    assert Path(result.location) == (tmp_path / "restored.db").resolve()
    restored = make_engine(file_url(tmp_path / "restored.db"))
    try:
        assert bk.book_diff(engine, restored) == []
        assert bk.verify(tmp_path / "b", target) == []
        with restored.begin() as conn:
            assert ledger.verify_chain(conn, cid) is None
            stored = conn.execute(select(m.ledger_entry.c.debit).order_by(m.ledger_entry.c.line_no)).scalars().all()
            assert stored[0] == AMOUNT and isinstance(stored[0], Decimal)
        again = post_journal(restored, Decimal("10.00"), date(2026, 3, 6))
        assert again.seq == 2
        with restored.begin() as conn:
            ctx = company_ctx(conn)
            assert ledger.verify_chain(conn, cid) is None
            assert ledger.trial_balance_difference(ctx) == 0
    finally:
        restored.dispose()
        engine.dispose()
    no_leftovers(tmp_path)


def test_restore_writes_its_end_times_in_the_form_of_every_other_time(tmp_path):
    """File books compare times as text, so the restore's two times take the books' one form."""
    engine, _cid = ready_books(tmp_path / "books.db")
    then = datetime.now(timezone.utc)
    with engine.begin() as conn:
        who = conn.execute(select(m.principal.c.id).limit(1)).scalar_one()
        conn.execute(m.principal_session.insert().values(
            id=new_id(), secret_sha256="a" * 64, principal_id=who, created_at=then, last_seen_at=then,
            idle_expires_at=then + timedelta(hours=1), expires_at=then + timedelta(hours=2)))
        conn.execute(m.principal_sign_in.insert().values(
            code_sha256="b" * 64, principal_id=who, created_at=then, expires_at=then + timedelta(hours=1),
            created_by="owner"))
    bk.backup(engine, tmp_path / "b")
    bk.restore(tmp_path / "b", bk.NewSqliteFile(tmp_path / "restored.db"))
    restored = make_engine(file_url(tmp_path / "restored.db"))
    try:
        with restored.connect() as conn:
            stored = [conn.execute(text("SELECT ended_at FROM principal_session")).scalar_one(),
                      conn.execute(text("SELECT used_at FROM principal_sign_in")).scalar_one()]
    finally:
        restored.dispose()
        engine.dispose()
    for value in stored:
        assert value == datetime.fromisoformat(value).astimezone(timezone.utc).isoformat()
        assert datetime.fromisoformat(value) >= then


def test_sqlite_restore_refuses_existing_file_and_leaves_it_untouched(tmp_path):
    """Restore never writes over a file. A live target keeps its books byte for byte."""
    engine, _cid = story_books(tmp_path / "books.db")
    other, _other_cid = ready_books(tmp_path / "other.db")
    post_journal(other, Decimal("7.50"))
    bk.backup(engine, tmp_path / "b")
    before = hashlib.sha256((tmp_path / "other.db").read_bytes()).hexdigest()
    with pytest.raises(bk.BackupRefused, match="already exists; restore never writes over anything"):
        bk.restore(tmp_path / "b", bk.NewSqliteFile(tmp_path / "other.db"))
    assert hashlib.sha256((tmp_path / "other.db").read_bytes()).hexdigest() == before
    assert list(tmp_path.glob("*.restore-*")) == []
    engine.dispose()
    other.dispose()


def test_attachment_survives_restore_to_a_new_stem(tmp_path):
    """An attachment opens from books restored under another name: the files root moves to the target stem."""
    engine, _cid = story_books(tmp_path / "books.db")
    with engine.begin() as conn:
        fid = files.put(company_ctx(conn), PDF, "application/pdf", ("journal", new_id()))
    bk.backup(engine, tmp_path / "b")

    bk.restore(tmp_path / "b", bk.NewSqliteFile(tmp_path / "moved.db"))
    restored = make_engine(file_url(tmp_path / "moved.db"))
    try:
        assert bk.book_diff(engine, restored) == []
        with restored.begin() as conn:
            ctx = company_ctx(conn)
            assert files.get(ctx, fid) == PDF
            root = files.root_dir(conn)
            marker = json.loads((root / files.ROOT_MARKER).read_text())
            assert marker["database"] == "moved"
        files.check_root(restored)
    finally:
        restored.dispose()
    with engine.begin() as conn:  # the source root is untouched
        assert files.get(company_ctx(conn), fid) == PDF
    engine.dispose()


def test_currency_seed_mismatch_refuses_before_publish(tmp_path):
    """The currency seed rows match exactly, or the restore refuses and leaves nothing."""
    engine, _cid = story_books(tmp_path / "books.db")
    bk.backup(engine, tmp_path / "b")
    engine.dispose()

    def forge(lines):
        out = []
        for line in lines:
            row = json.loads(line)
            if row["code"] == "USD":
                row["name"] = "Forged Dollar"
            out.append(json.dumps(row, separators=(",", ":"), ensure_ascii=False))
        return out

    rewrite_table(tmp_path / "b", "currency", forge)
    target = tmp_path / "restored.db"
    with pytest.raises(bk.BackupRefused) as caught:
        bk.restore(tmp_path / "b", bk.NewSqliteFile(target))
    assert str(caught.value) == REFUSAL
    assert bk.SQLITE_RESTORE_MESSAGE == REFUSAL
    assert not target.exists()
    assert not (files.files_dir() / files.root_name("restored")).exists()
    assert list(tmp_path.glob("*.restore-*")) == []


def test_old_revision_paths_refuse_on_sqlite_with_exact_words(tmp_path):
    """The older-revision route and an old backup both refuse, writing nothing."""
    engine, _cid = story_books(tmp_path / "books.db")
    bk.backup(engine, tmp_path / "b")
    engine.dispose()

    target = tmp_path / "one.db"
    with pytest.raises(bk.BackupRefused) as caught:
        restore_upgrade.restore(tmp_path / "b", bk.NewSqliteFile(target))
    assert str(caught.value) == REFUSAL
    assert not target.exists()

    old = tmp_path / "oldb"
    shutil.copytree(tmp_path / "b", old)
    man = json.loads((old / "MANIFEST.json").read_text())
    man["core_revision"] = core_revisions()[5]  # an old revision, not this engine's head
    (old / "MANIFEST.json").write_text(json.dumps(man))
    target2 = tmp_path / "two.db"
    with pytest.raises(bk.BackupRefused) as caught2:
        bk.restore(old, bk.NewSqliteFile(target2))
    assert str(caught2.value) == REFUSAL
    assert not target2.exists()
    assert list(tmp_path.glob("*.restore-*")) == []


def test_reflected_backup_restores_equal_on_sqlite(tmp_path):
    """The service exporter reads the catalog. On SQLite it writes the same table bytes, and they restore."""
    engine, _cid = story_books(tmp_path / "books.db")
    bk.backup(engine, tmp_path / "plain")
    reflect_backup(engine, tmp_path / "b")
    plain = {f.name: f.read_bytes() for f in (tmp_path / "plain" / "tables").glob("*.jsonl")}
    reflected = {f.name: f.read_bytes() for f in (tmp_path / "b" / "tables").glob("*.jsonl")}
    assert reflected == plain
    target = bk.NewSqliteFile(tmp_path / "restored.db")
    bk.restore(tmp_path / "b", target)
    restored = make_engine(file_url(tmp_path / "restored.db"))
    try:
        assert bk.book_diff(engine, restored) == []
        assert bk.verify(tmp_path / "b", target) == []
    finally:
        restored.dispose()
        engine.dispose()


def test_retention_retire_runs_on_sqlite(tmp_path):
    """The retention job's date and database-exists branches run on SQLite."""
    engine, _cid = story_books(tmp_path / "books.db")
    with engine.begin() as conn:
        fid = files.put(company_ctx(conn), PDF, "application/pdf", ("journal", new_id()))
        conn.execute(update(m.file_object).where(m.file_object.c.id == fid)
                     .values(retention_until=date(2020, 1, 1)))
    outcome = retention.retire(engine)
    assert outcome["retired"] == 1 and outcome["files_removed"] == 1
    with engine.begin() as conn:
        with pytest.raises(Refusal):
            files.get(company_ctx(conn), fid)
    engine.dispose()


def recorded_backfills(monkeypatch, *revisions: str) -> list[str]:
    """Register one backfill for each revision, in the order given. Returns the list their calls go into.
    The registry is put back after the test."""
    calls: list[str] = []
    monkeypatch.setattr(backfills, "REGISTRY", {})
    for revision in revisions:
        backfills.register(revision, lambda conn, revision=revision: calls.append(revision), [])
    return calls


def test_sqlite_restore_runs_the_backfills_of_each_chain_oldest_first(tmp_path, monkeypatch):
    """A restore that crosses two backfills of one chain runs the older first: core, then each app's chain,
    an app after the app it depends on."""
    engine, _cid = story_books(tmp_path / "books.db")
    bk.backup(engine, tmp_path / "b")
    engine.dispose()
    core_chain, app_chains = backup_reflect.chains()
    # A backup restores only at its own revision, so the newer revisions stand on top of the chains here.
    later = {**app_chains, "sales": ["sales_later", *app_chains["sales"]],
             "sales_quotes": ["quotes_later", *app_chains["sales_quotes"]]}
    monkeypatch.setattr(backup_reflect, "chains", lambda: (["core_later_2", "core_later_1", *core_chain], later))
    calls = recorded_backfills(monkeypatch, "sales_later", "core_later_2", "quotes_later", "core_later_1")
    bk.restore(tmp_path / "b", bk.NewSqliteFile(tmp_path / "restored.db"))
    assert calls == ["core_later_1", "core_later_2", "quotes_later", "sales_later"]


def test_a_backup_at_head_has_no_backfill_to_run_and_an_older_one_names_its_columns(monkeypatch):
    core_chain, app_chains = backup_reflect.chains()
    heads = {chain[0] for chain in app_chains.values()}
    monkeypatch.setattr(backfills, "REGISTRY", {})
    backfills.register(core_chain[0], lambda conn: None, [("company", "name")])
    backfills.register(app_chains["sales"][0], lambda conn: None, [("sales_invoice", "number")])
    assert bk._backfills_to_run(core_chain[0], heads) == ([], set())
    older = (heads - {app_chains["sales"][0]}) | {app_chains["sales"][1]}
    run, allowed = bk._backfills_to_run(core_chain[1], older)
    assert run == [core_chain[0], app_chains["sales"][0]]
    assert allowed == {("company", "name"), ("sales_invoice", "number")}


def test_the_file_books_update_runs_the_same_order(monkeypatch):
    core_chain, app_chains = backup_reflect.chains()
    sales, quotes = app_chains["sales"], app_chains["sales_quotes"]
    expected = [core_chain[1], core_chain[0], quotes[1], quotes[0], sales[1], sales[0]]
    calls = recorded_backfills(monkeypatch, *reversed(expected))
    plan = {"from_core": core_chain[2], "to_core": core_chain[0],
            "befores": {"sales": sales[2], "sales_quotes": quotes[2]},
            "afters": {"sales": sales[0], "sales_quotes": quotes[0]}}
    books_update._run_between_backfills(None, plan)
    assert calls == expected


# --- between PostgreSQL and file books, in both directions ---------------------
# These need a server that can create databases. Where none answers, they skip.


def pg_admin_or_skip():
    url = os.environ.get("ERPCLAW_PG_TEST_URL")
    if not url:
        pytest.skip("no PostgreSQL test URL is set")
    admin = make_url(url).set(database="postgres")
    probe = create_engine(admin, poolclass=NullPool, connect_args={"connect_timeout": 3}, hide_parameters=True)
    try:
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("no PostgreSQL server answers")
    finally:
        probe.dispose()
    return admin


@pytest.fixture
def pg_databases():
    """PostgreSQL database names for the tests that cross editions, each dropped when the fixture ends.

    Creating is the default, for books a test builds itself. Without
    creating, only the name is picked and registered for the drop:
    restore makes its own target database and refuses one that
    already exists, so a restore target must start unmade.
    """
    admin = pg_admin_or_skip()
    made: list[str] = []

    def fresh(create: bool = True) -> tuple[str, str]:
        name = f"backup_books_{secrets.token_hex(4)}_test"
        made.append(name)
        url = admin.set(database=name).render_as_string(hide_password=False)
        if not create:
            return name, url
        engine_admin = create_engine(admin, poolclass=NullPool, isolation_level="AUTOCOMMIT",
                                     hide_parameters=True)
        try:
            with engine_admin.connect() as conn:
                conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
                return name, url
        finally:
            engine_admin.dispose()

    yield fresh
    dropper = create_engine(admin, poolclass=NullPool, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        with dropper.connect() as conn:
            for name in made:
                conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        dropper.dispose()


def make_pg_books(url: str):
    engine = make_engine(url)
    cid = create_own_books(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1, status="ready"))
        conn.execute(update(m.company).where(m.company.c.id == cid).values(created_at=BOUNDARY))
    post_journal(engine, AMOUNT)
    return engine, cid


@pytest.mark.postgres_only("backup across editions needs a PostgreSQL server")
def test_postgres_backup_restores_into_sqlite(tmp_path, pg_databases):
    """A PostgreSQL backup restores into file books. Equal books, seeds included, one new entry posts."""
    _name, source_url = pg_databases()
    source, cid = make_pg_books(source_url)
    bk.backup(source, tmp_path / "b")
    target = bk.NewSqliteFile(tmp_path / "restored.db")
    bk.restore(tmp_path / "b", target)
    restored = make_engine(file_url(tmp_path / "restored.db"))
    try:
        assert bk.book_diff(source, restored) == []
        with restored.begin() as conn:
            assert ledger.verify_chain(conn, cid) is None
        assert post_journal(restored, Decimal("10.00"), date(2026, 3, 6)).seq == 2
    finally:
        restored.dispose()
        source.dispose()


@pytest.mark.postgres_only("backup across editions needs a PostgreSQL server")
def test_sqlite_backup_restores_into_postgres(tmp_path, pg_databases):
    """A file books backup restores into PostgreSQL. Equal books, seeds included, one new entry posts."""
    engine, cid = story_books(tmp_path / "books.db")
    bk.backup(engine, tmp_path / "b")
    # The restore creates its own target database and refuses one that already exists, so the name is
    # registered for the fixture's drop without making the database here. The drop runs even on failure.
    name, _url = pg_databases(create=False)
    admin_url = make_url(os.environ["ERPCLAW_PG_TEST_URL"]).set(database="postgres").render_as_string(
        hide_password=False)
    restored = None
    try:
        bk.restore(tmp_path / "b", bk.NewPostgresDatabase(admin_url, name))
        restored = make_engine(make_url(admin_url).set(database=name).render_as_string(hide_password=False))
        assert bk.book_diff(engine, restored) == []
        with restored.begin() as conn:
            assert ledger.verify_chain(conn, cid) is None
        assert post_journal(restored, Decimal("10.00"), date(2026, 3, 6)).seq == 2
    finally:
        if restored is not None:
            restored.dispose()
        engine.dispose()


@pytest.mark.postgres_only("attachment restore needs a PostgreSQL server")
def test_attachment_crosses_postgres_to_sqlite(tmp_path, pg_databases):
    """An attachment crosses from PostgreSQL to file books. The stored file opens from the restored books."""
    _name, source_url = pg_databases()
    source, _cid = make_pg_books(source_url)
    with source.begin() as conn:
        fid = files.put(company_ctx(conn), PDF, "application/pdf", ("journal", new_id()))
    bk.backup(source, tmp_path / "b")
    bk.restore(tmp_path / "b", bk.NewSqliteFile(tmp_path / "moved.db"))
    restored = make_engine(file_url(tmp_path / "moved.db"))
    try:
        with restored.begin() as conn:
            assert files.get(company_ctx(conn), fid) == PDF
        files.check_root(restored)
    finally:
        restored.dispose()
        source.dispose()
