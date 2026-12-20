"""One person, one company, and the automatic rebuild on SQLite.

Every test here runs on a local SQLite file. None needs a server.
PostgreSQL paths are untouched. Money stays Decimal.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from erpclaw_books_server import signin, users
from erpclaw_books_server.app import main as server_main
from erpclaw_core import administration, backfills, books_create, books_update, db, dialect, door, grants, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.db import make_engine, mark_demo
from erpclaw_core.dialect import SINGLE_PERSON_MESSAGE
from erpclaw_core.migrate import core_head, core_revisions
from erpclaw_core.principals import OWNER, code_digest
from erpclaw_core.setup import create_company, create_own_books, insert_standard_leaves, open_year

POSTING_DAY = date(2026, 3, 5)
SNAPSHOT_TABLES = ("company", "principal", "principal_grant", "principal_sign_in",
                   "principal_session", "posting", "ledger_entry")


def file_url(tmp_path, name="books.db"):
    return "sqlite:///" + str(tmp_path / name)


def ready_books(tmp_path, name="books.db"):
    """Fresh SQLite books with the demo mark, one ready company, 2026 open.

    Returns (engine, url, company_id). The mark is the one the real
    setup expects: with a test date set, unmarked books refuse to run.
    """
    url = file_url(tmp_path, name)
    engine = make_engine(url, create=True)
    cid = create_own_books(engine)
    mark_demo(engine)
    with engine.begin() as conn:
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
        conn.execute(m.company.update().where(m.company.c.id == cid).values(
            name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready"))
    return engine, url, cid


def post_journal(engine, amount="10.00"):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        bank = ledger.account_by_number(ctx, "1100")["id"]
        sales = ledger.account_by_number(ctx, "4100")["id"]
        return ledger.post(ctx, POSTING_DAY, "journal", new_id(), [
            ledger.Line(bank, debit=Decimal(amount)),
            ledger.Line(sales, credit=Decimal(amount)),
        ])


def snapshot(engine):
    """Row counts of the tables these refusals must not change."""
    with engine.connect() as conn:
        return {name: conn.execute(text(f"SELECT COUNT(*) FROM {name}")).scalar_one()
                for name in SNAPSHOT_TABLES}


def seed_dormant(engine, cid, name="second"):
    """A second principal row by hand, past the creation refusal. Returns its id."""
    pid = new_id()
    with engine.begin() as conn:
        conn.execute(m.principal.insert().values(
            id=pid, name=name, kind="person", disabled=False, grants_version=1,
            token_sha256=None, created_at=now()))
        for perm in m.PERMISSIONS:
            conn.execute(m.principal_grant.insert().values(
                principal_id=pid, company_id=cid, permission=perm))
    return pid


def set_cli_env(monkeypatch, url):
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", url)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", url)
    monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", url)


def test_second_person_refused_at_every_choke_point(tmp_path, monkeypatch, capsys):
    """Each mint path refuses a second person, with the exact words."""
    engine, url, cid = ready_books(tmp_path)
    set_cli_env(monkeypatch, url)
    before = snapshot(engine)

    def mint(fn):
        with engine.begin() as conn:
            return fn(conn)

    acts = [
        lambda: mint(lambda c: administration.add_principal(c, "second", ["view"], [cid])),
        lambda: mint(lambda c: administration.issue_token(c, "second")),
        lambda: mint(lambda c: administration.mint_sign_in_code(c, "second", "owner")),
        lambda: mint(lambda c: administration.add_person(c, "second", "viewer", cid)),
    ]
    for role in ("viewer", "bookkeeper", "manager"):
        acts.append(lambda role=role: mint(
            lambda c: administration.add_person(c, f"person-{role}", role, cid)))
        acts.append(lambda role=role: mint(
            lambda c: administration.add_principal(c, f"principal-{role}", ["view"], [cid])))
    for act in acts:
        with pytest.raises(Refusal) as caught:
            act()
        assert caught.value.message == SINGLE_PERSON_MESSAGE
        assert caught.value.code == "single_person"

    owner = door.person(engine)
    card = door.act(engine, "add_person", {"name": "Card Person", "role": "viewer"}, owner)
    assert card["kind"] == "refusal" and card["text"] == SINGLE_PERSON_MESSAGE

    assert users.main(["--name", "second"]) == 1
    out, err = capsys.readouterr()
    assert out == ""  # no token, no code is printed
    assert err.strip() == SINGLE_PERSON_MESSAGE

    assert snapshot(engine) == before
    with engine.connect() as conn:
        names = conn.execute(select(m.principal.c.name)).scalars().all()
    assert names == [OWNER]


def test_owner_token_and_code_still_work(tmp_path, monkeypatch, capsys):
    """The owner mints, signs in once, and cannot reuse the code."""
    engine, url, cid = ready_books(tmp_path)
    set_cli_env(monkeypatch, url)
    before = snapshot(engine)

    with engine.begin() as conn:
        token = administration.issue_token(conn, OWNER)
    assert token
    with engine.begin() as conn:
        code = administration.mint_sign_in_code(conn, OWNER, "owner")
    secret = signin.sign_in(engine, OWNER, code, "test browser")
    assert secret and signin.who(engine, secret)["name"] == OWNER
    with pytest.raises(signin.SignInRefused):
        signin.sign_in(engine, OWNER, code, "test browser")

    assert users.main(["--name", OWNER]) == 0
    out, _err = capsys.readouterr()
    assert out.startswith("token: ") and "\ncode: " in out

    with engine.connect() as conn:
        names = conn.execute(select(m.principal.c.name)).scalars().all()
    assert names == [OWNER]
    after = snapshot(engine)
    assert after["principal"] == before["principal"] == 1
    assert after["posting"] == 0


def test_dormant_principal_cannot_sign_in_or_approve(tmp_path):
    """The second wall. A seeded dormant principal still refuses."""
    engine, url, cid = ready_books(tmp_path)
    dormant_id = seed_dormant(engine, cid)
    with engine.begin() as conn:
        conn.execute(m.principal_sign_in.insert().values(
            code_sha256=code_digest("DORMANTCODE"), principal_id=dormant_id,
            created_at=now(), expires_at=now() + timedelta(minutes=10),
            used_at=None, created_by="owner"))

    owner = door.person(engine)
    card = door.act(engine, "record_journal", {
        "date": "2026-03-05",
        "lines": [{"account": "1100", "debit": "10.00"},
                  {"account": "4100", "credit": "10.00"}]}, owner)
    assert card["kind"] == "card", card
    before = snapshot(engine)

    with pytest.raises(signin.SignInRefused) as caught:
        signin.sign_in(engine, "second", "DORMANTCODE", "test browser")
    assert str(caught.value) == SINGLE_PERSON_MESSAGE

    dormant = {"id": dormant_id, "name": "second", "grants_version": 1}
    refused = door.approve(engine, card["card_id"], card["digest"], dormant)
    assert refused["kind"] == "refusal"
    assert refused["text"] == SINGLE_PERSON_MESSAGE
    with engine.connect() as conn:
        status = conn.execute(select(m.approval.c.status).where(
            m.approval.c.id == card["card_id"])).scalar_one()
    assert status == "pending"
    assert snapshot(engine) == before

    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with engine.begin() as conn:
        assert ledger.verify_chain(conn, cid) is None


def test_second_company_refused_in_one_file(tmp_path):
    """A second company in one file refuses, by every path."""
    engine, url, cid = ready_books(tmp_path)
    post_journal(engine)
    before = snapshot(engine)

    with pytest.raises(Refusal) as caught:
        create_company(engine, "Second Co")
    assert caught.value.message == "These books already exist."

    with pytest.raises(Refusal) as caught:
        create_own_books(engine)
    assert caught.value.message == "These books already exist."

    assert snapshot(engine) == before
    with engine.begin() as conn:
        assert ledger.verify_chain(conn, cid) is None


def test_sqlite_url_helpers_and_postgresql_forms_kept(tmp_path, monkeypatch):
    """One file URL stands for all three variables. PostgreSQL forms stay."""
    url = file_url(tmp_path)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", url)
    monkeypatch.delenv("ERPCLAW_MIGRATION_URL", raising=False)
    assert db.database_url() == url
    assert db.migration_url() == url
    assert db.runtime_role() == ""

    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", file_url(tmp_path, "other.db"))
    with pytest.raises(db.RoleRefused):
        db.migration_url()

    monkeypatch.delenv("ERPCLAW_MIGRATION_URL", raising=False)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", "postgresql://runtime@dbhost/books")
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", "postgresql://owner@dbhost/books")
    assert db.database_url() == "postgresql://runtime@dbhost/books"
    assert db.migration_url() == "postgresql://owner@dbhost/books"
    assert db.runtime_role() == "runtime"


def test_books_create_on_sqlite_file(tmp_path, monkeypatch, capsys):
    """The create command needs only the one file URL."""
    url = file_url(tmp_path)
    set_cli_env(monkeypatch, url)
    assert books_create.main([]) == 0
    out, _err = capsys.readouterr()
    assert out.startswith("books made, company ")

    engine = make_engine(url)
    with engine.connect() as conn:
        assert conn.execute(select(m.company.c.id)).scalars().all()
        marks = conn.execute(text("SELECT mark FROM erpclaw_books")).scalars().all()
    assert marks == ["erpclaw-engine-books-v1"]
    engine.dispose()

    assert books_create.main([]) == 1
    _out, err = capsys.readouterr()
    assert "These books already exist." in err


def test_server_check_on_sqlite_skips_role_validation(tmp_path, monkeypatch, capsys):
    """--check prints the file line. No role validation runs."""
    engine, url, cid = ready_books(tmp_path)
    engine.dispose()
    set_cli_env(monkeypatch, url)

    def fail_validation(_engine):
        raise AssertionError("role validation ran on SQLite")

    monkeypatch.setattr(grants, "validate_runtime_session", fail_validation)
    assert server_main(["--check"]) == 0
    out, _err = capsys.readouterr()
    assert "database=sqlite:///" in out
    assert "listen=" in out


def fake_old_books(engine):
    """The old shape: core stamped two revisions back, one column gone, one record gone.

    Returns the plugin whose install record was removed."""
    from erpclaw_core.plugins import REGISTRY, load_plugins

    load_plugins()
    recorded = None
    with engine.begin() as conn:
        stamp = core_revisions()[2]
        conn.execute(text("UPDATE alembic_version SET version_num = :v WHERE version_num = :h"),
                     {"v": stamp, "h": core_head()})
        conn.exec_driver_sql("ALTER TABLE company DROP COLUMN time_zone")
        names = conn.execute(select(m.plugin_install.c.name)).scalars().all()
        recorded = sorted(n for n in names
                          if REGISTRY.plugins[n].migrations is None)[0]
        conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == recorded))
    return recorded


def test_sqlite_upgrade_rebuilds_automatically(tmp_path, monkeypatch, capsys):
    """One command, safe, with its backfill: the automatic rebuild."""
    engine, url, cid = ready_books(tmp_path)
    post_journal(engine)
    with engine.connect() as conn:
        identity_before = db.books_id(conn)
    missing_record = fake_old_books(engine)
    engine.dispose()
    set_cli_env(monkeypatch, url)

    def upper_company_name(conn):
        conn.execute(m.company.update().values(name=func.upper(m.company.c.name)))

    backfills.register(core_head(), upper_company_name, [("company", "name")])
    try:
        assert books_update.main([]) == 0
    finally:
        backfills.REGISTRY.pop(core_head(), None)
    out, err = capsys.readouterr()
    assert err == ""
    assert "Books are now up to date:" in out
    assert "Backup kept at " in out and "Previous books kept at " in out

    backup_dir = next(p for p in tmp_path.glob("books-backup-*") if p.is_dir())
    manifest = json.loads((backup_dir / "MANIFEST.json").read_text())
    assert manifest["format"] == 1
    assert (backup_dir / "tables" / "posting.jsonl").exists()
    assert (tmp_path / "books.db.prev").exists()
    assert not (tmp_path / "books.db.rebuild").exists()

    rebuilt = make_engine(url)
    with rebuilt.begin() as conn:
        stamps = set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        assert core_head() in stamps
        assert conn.execute(select(m.company.c.name).where(
            m.company.c.id == cid)).scalar_one() == "TEST CO"  # the backfill ran
        assert conn.execute(select(m.company.c.time_zone).where(
            m.company.c.id == cid)).scalar_one() is None  # the new column took its default
        rows = conn.execute(select(m.plugin_install.c.name, m.plugin_install.c.status).where(
            m.plugin_install.c.name == missing_record)).all()
        assert rows == [(missing_record, "disabled")]
        audits = conn.execute(text(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'update_books'")).scalar_one()
        assert audits == 1
        assert db.books_id(conn) == identity_before
        assert ledger.verify_chain(conn, cid) is None
    again = post_journal(rebuilt)
    assert again.seq == 2
    rebuilt.dispose()

    # A stop between the renames: the next run finishes the swap first.
    live = tmp_path / "books.db"
    prev = tmp_path / "books.db.prev"
    live.replace(prev)
    live.touch()
    assert books_update.main([]) == 0
    out, _err = capsys.readouterr()
    assert "already up to date" in out
    recovered = make_engine(url)
    with recovered.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM posting")).scalar_one() == 2
    recovered.dispose()


def test_newer_books_refused_by_rebuild_preflight(tmp_path, monkeypatch, capsys):
    """Newer books refuse with the existing words, untouched."""
    engine, url, cid = ready_books(tmp_path)
    post_journal(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '9999_unknown' "
                          "WHERE version_num = :h"), {"h": core_head()})
    before = snapshot(engine)
    engine.dispose()
    set_cli_env(monkeypatch, url)

    assert books_update.main([]) == 1
    _out, err = capsys.readouterr()
    assert err.strip() == books_update.NEWER
    assert list(tmp_path.glob("books-backup-*")) == []

    kept = make_engine(url)
    assert snapshot(kept) == before
    kept.dispose()


def test_failed_rebuild_keeps_old_books_and_backup(tmp_path, monkeypatch, capsys):
    """A broken build refuses, names the backup, changes nothing."""
    engine, url, cid = ready_books(tmp_path)
    post_journal(engine)
    fake_old_books(engine)
    before = snapshot(engine)
    engine.dispose()
    set_cli_env(monkeypatch, url)

    def broken_build(_conn, _tables, heads=None):
        raise RuntimeError("broken new schema")

    monkeypatch.setattr(dialect, "create_sqlite_schema", broken_build)
    assert books_update.main([]) == 1
    _out, err = capsys.readouterr()
    assert "Backup kept at " in err
    assert not (tmp_path / "books.db.rebuild").exists()
    assert list(tmp_path.glob("books-backup-*"))

    kept = make_engine(url)
    assert snapshot(kept) == before
    with kept.begin() as conn:
        assert ledger.verify_chain(conn, cid) is None
    kept.dispose()

