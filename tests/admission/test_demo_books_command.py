"""The owner command that makes demo books and adds an app that is not signed to them.

`create` makes demo books only in an empty database, never in the Store build
or on file books, and not beside real books on the same server. `add` reads
nothing of the app and writes nothing before it knows that the books were made
as demo books: on real books, also with the demo mark written by SQL, it
refuses and leaves no folder and no row. On demo books it adds the app switched
off, and again with new files under the same version. Its code runs only in
child processes, never in the test process.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import shutil
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from approved import other_url
from conftest import PG_URL
from erpclaw_core import admission, demo_books, models as m
from erpclaw_core.db import DEMO_MARK, demo_from_birth, make_engine, owner
from erpclaw_core.manifest import BuildRecord, build_record
from erpclaw_core.setup import create_own_books

from wheels import DISTRIBUTION, MANIFEST_DIGEST, NAME, VERSION, build_wheel, wheel_members

MADE = "Demo books made. They stay demo books for ever. Never put real business data in them."
NOT_EMPTY = "This database is not empty. Demo books need an empty database. Nothing was changed."
NOT_DEMO = ("These books were not made as demo books. An app that is not signed runs only in demo books. "
            "Nothing was changed.")
MAKE_FIRST = "Make demo books first with erpclaw-demo-books create, in an empty database."
PICKS = ("The books address picks its database with service, dbname or database. Name the database in the address "
         "itself.")
NEIGHBOUR = ("The database {name} on this database server holds books that are not demo books, or ERPClaw "
             "cannot look into it. An app that is not signed does not run on the same server. Put the demo books on a "
             "database server of their own.")
MIGRATION = ("The migration file {file} already ran in these books and is not the same any more. Put the change "
             "in a new migration file, or start again with empty demo books. Nothing was changed.")
ADDED = ("Tip jar {version} is in these demo books, switched off. It is not signed and nobody reviewed it. Start "
         "the books server and switch it on in the chat.")
AGAIN = ("Tip jar {version} is in these demo books with its new files. It is not signed and nobody reviewed it. "
         "Start the books server again.")
MOVED = ("The folder of Tip jar {version}, which these books hold, is not in the apps folder, so its migration "
         "files cannot be compared. An earlier add that did not end moved it to {folder}: move it back to "
         "{target}, or start again with empty demo books.")
NO_OLD_FOLDER = ("The folder of Tip jar {version}, which these books hold, is not in the apps folder, so its "
                 "migration files cannot be compared. Start again with empty demo books. Nothing was changed.")
NO_FOLDER = "ERPCLAW_APPROVED_APPS names no folder for the app. Nothing was changed."
OLD_KEPT = "The old folder of the app is kept at {folder}."
APPROVAL_KEPT = ("The approval of the new files of Tip jar {version} stays in these books, but those files are not in "
                 "them.")
BUSY = ("Another erpclaw-demo-books add is at work in this apps folder. Run this command again when it has ended. "
        "Nothing was changed.")
WARNING = ("Do not add an app that you did not write or did not read: its code can read all that your computer "
           "user can read.")
WHAT_IT_ADDS = ["Adds: Record tips received, thank the giver, and list the tips.",
                "Connects to: Nothing outside this computer."]
NOTHING = " Nothing was changed."


def _admin():
    return create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                         poolclass=NullPool)


@contextmanager
def _database(name: str, owner_role: str | None = None):
    """A new, empty database on the test server, of `owner_role` when one is named, dropped afterwards; yields
    the URL of the test server's own login."""
    admin = _admin()
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"' + (f" OWNER {owner_role}" if owner_role else ""))
    try:
        yield other_url(PG_URL, name)
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


@contextmanager
def _runtime_login(kind: str = "rt"):
    """A login of its own with no rights beyond those of PUBLIC (the runtime login, unless `kind` names another),
    dropped afterwards (after the databases that granted it rights); yields (name, password)."""
    role, password = f"erpclaw_demo_{kind}_{secrets.token_hex(4)}", secrets.token_hex(16)
    admin = _admin()
    with admin.connect() as conn:
        conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
    try:
        yield role, password
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{role}'")
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
        admin.dispose()


def _use(monkeypatch, owner_url: str, login: tuple[str, str], apps=None) -> None:
    """The command's environment: the owner login, the runtime login of the same database, the apps folder."""
    role, password = login
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", owner_url)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", make_url(owner_url).set(username=role, password=password)
                       .render_as_string(hide_password=False))
    if apps is not None:
        monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(apps))


def _run(capsys, *args) -> tuple[int, list[str], list[str]]:
    code = demo_books.main(list(args))
    out, err = capsys.readouterr()
    return code, out.splitlines(), err.splitlines()


def _tree(folder) -> list[str]:
    """Every folder and file under `folder`, as paths relative to it."""
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def _tables(url: str) -> list[str]:
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return sorted(inspect(conn).get_table_names())
    finally:
        engine.dispose()


def _rows(url: str, table) -> list[dict]:
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return [dict(row) for row in conn.execute(select(table)).mappings()]
    finally:
        engine.dispose()


def test_create_makes_demo_books_only_in_an_empty_database(tmp_path, monkeypatch, capsys):
    """Refused in the Store build, on file books, on a database with one table (or a materialized view) and
    beside real books on the same server, each leaving the database as it was. On an empty database it makes
    books that were made as demo books."""
    with _runtime_login() as login, _database(f"erpclaw_demo_{secrets.token_hex(4)}_test") as url:
        _use(monkeypatch, url, login)
        with monkeypatch.context() as mp:
            mp.setattr("erpclaw_core.manifest._build_record",
                       BuildRecord(store_build=True, bundled=build_record().bundled))
            assert _run(capsys, "create") == (1, [], [admission.STORE_BUILD_WORDS + NOTHING])
        with monkeypatch.context() as mp:
            mp.setenv("ERPCLAW_DATABASE_URL", f"sqlite:///{tmp_path / 'books_test.db'}")
            assert _run(capsys, "create") == (1, [], [admission.FILE_BOOKS_WORDS + NOTHING])
            assert not (tmp_path / "books_test.db").exists()
        assert _tables(url) == []

        engine = create_engine(url, poolclass=NullPool)
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE notes (id integer)")
        assert _run(capsys, "create") == (1, [], [NOT_EMPTY])
        assert _tables(url) == ["notes"]
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE notes")
            conn.exec_driver_sql("CREATE SCHEMA other")  # a table in a schema of its own counts too
            conn.exec_driver_sql("CREATE TABLE other.notes (id integer)")
        assert _run(capsys, "create") == (1, [], [NOT_EMPTY])
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE other.notes")
            conn.exec_driver_sql("CREATE MATERIALIZED VIEW other.figures AS SELECT 42 AS figure")  # data too
        assert _run(capsys, "create") == (1, [], [NOT_EMPTY])
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA other CASCADE")
        engine.dispose()

        with monkeypatch.context() as mp:  # the runtime address picks its database by a query key
            role, password = login
            mp.setenv("ERPCLAW_DATABASE_URL", make_url(url).set(username=role, password=password)
                      .update_query_dict({"service": "elsewhere"}).render_as_string(hide_password=False))
            assert _run(capsys, "create") == (1, [], [PICKS + NOTHING])
        assert _tables(url) == []

        real_name = f"erpclaw_real_{secrets.token_hex(4)}"
        with _database(real_name) as real_url:
            real = make_engine(real_url)
            try:
                create_own_books(real)
            finally:
                real.dispose()
            assert _run(capsys, "create") == (1, [], [NEIGHBOUR.format(name=real_name) + NOTHING])
            assert _tables(url) == []

        assert _run(capsys, "create") == (0, [MADE], [])
        made = create_engine(url, poolclass=NullPool)
        try:
            with made.connect() as conn:
                assert demo_from_birth(conn) is True
        finally:
            made.dispose()
        assert _run(capsys, "create") == (1, [], [NOT_EMPTY])


def test_add_changes_nothing_in_real_books_and_adds_the_app_to_demo_books(tmp_path, monkeypatch, capsys):
    """Real books, then the same books with the demo mark written by SQL: refused before the app file is read, with no
    apps folder, no approval row and nothing of the app imported. Demo books: the app is added switched off, with an
    approval row of no signature and the manifest digest the child process found; then again with new files under
    the same version. New files whose migration fails in the owner update: refused, and the approval row this add
    wrote, the new folder and the moved folder are all taken back; an approval row for the same files that an
    earlier add wrote stays; when that row and the old folder cannot be taken back, the words say so, with no line
    that says nothing was changed. A changed migration file that already ran refuses and changes nothing. A refusal
    after the add leaves nothing new, in the apps folder or beside it, also when the apps folder is not there yet.
    While another add holds the apps folder, and when the folder of the recorded version was moved out by an add
    that did not end, add refuses and names it. A manifest check request that names an empty digest is refused as a
    signed one is."""
    apps = tmp_path / "apps"
    read = []
    real_inspect = admission.inspect_wheel

    def reading(path):
        read.append(path)
        return real_inspect(path)

    monkeypatch.setattr(admission, "inspect_wheel", reading)
    wheel = build_wheel(tmp_path / "tip_jar.whl")
    with (_runtime_login() as login,
          _database(f"erpclaw_books_{secrets.token_hex(4)}_test") as real_url,
          _database(f"erpclaw_demo_{secrets.token_hex(4)}_test") as demo_url):
        real = make_engine(real_url)
        try:
            create_own_books(real, runtime_role=login[0])
            _use(monkeypatch, real_url, login, apps)
            assert _run(capsys, "add", str(wheel)) == (1, [], [NOT_DEMO, MAKE_FIRST, WARNING])
            with real.begin() as conn:
                conn.execute(owner.insert().values(mark=DEMO_MARK))
            assert _run(capsys, "add", str(wheel)) == (1, [], [NOT_DEMO, MAKE_FIRST, WARNING])
        finally:
            real.dispose()
        assert read == [] and not apps.exists()
        assert _rows(real_url, m.app_approval) == [] and _rows(real_url, m.plugin_install) != []
        assert all(row["name"] != NAME for row in _rows(real_url, m.plugin_install))
        assert NAME not in sys.modules

        _use(monkeypatch, demo_url, login, apps)
        assert _run(capsys, "create") == (0, [MADE], [])
        code, out, err = _run(capsys, "add", str(wheel))
        assert (code, out) == (0, [*WHAT_IT_ADDS, ADDED.format(version=VERSION), WARNING]), err
        first = admission.inspect_wheel(wheel).files_digest
        assert [(a["distribution"], a["version"], a["manifest_digest"], a["files_digest"], a["signature_id"])
                for a in _rows(demo_url, m.app_approval)] == [(DISTRIBUTION, VERSION, MANIFEST_DIGEST, first, "")]
        [row] = [r for r in _rows(demo_url, m.plugin_install) if r["name"] == NAME]
        assert (row["version"], row["status"], row["artifact_digest"]) == (VERSION, "disabled", first)
        folder = apps / DISTRIBUTION / VERSION
        assert admission.files_digest(folder) == first

        members = wheel_members()
        members[f"{NAME}/tips.py"] += b"\n# a change of the code, the same version\n"
        changed = build_wheel(tmp_path / "tip_jar_changed.whl", members.items())
        second = admission.inspect_wheel(changed).files_digest
        code, out, err = _run(capsys, "add", str(changed))
        assert (code, out) == (0, [*WHAT_IT_ADDS, AGAIN.format(version=VERSION), WARNING]), err
        assert sorted(a["files_digest"] for a in _rows(demo_url, m.app_approval)) == sorted([first, second])
        [row] = [r for r in _rows(demo_url, m.plugin_install) if r["name"] == NAME]
        assert (row["version"], row["status"], row["artifact_digest"]) == (VERSION, "disabled", second)
        assert admission.files_digest(folder) == second
        assert sorted(path.name for path in tmp_path.iterdir() if path.name.startswith(".erpclaw-demo-old-")) == []

        members = wheel_members()  # new files whose migration fails in the owner update
        members[f"{NAME}/tips.py"] += b"\n# a change of the code, the same version\n"
        members[f"{NAME}/migrations/versions/tip_jar_0003_fails.py"] = (
            b'"""A migration that fails."""\nfrom alembic import op\n\nrevision = "tip_jar_0003"\n'
            b'down_revision = "tip_jar_0002"\nbranch_labels = None\ndepends_on = None\ncreates = ()\n\n\n'
            b'def upgrade() -> None:\n    op.execute("SELECT * FROM no_such_table_here")\n\n\n'
            b'def downgrade() -> None:\n    pass\n')
        failing = build_wheel(tmp_path / "tip_jar_failing.whl", members.items())
        approvals = _rows(demo_url, m.app_approval)
        before_failing = _tree(apps)
        code, out, err = _run(capsys, "add", str(failing))
        assert (code, out, err[-1]) == (1, [], WARNING), err
        assert any("no_such_table_here" in line for line in err[:-1]), err
        assert err[-2].endswith("Nothing was changed."), err  # true now: all that the add wrote is taken back
        assert _rows(demo_url, m.app_approval) == approvals
        assert _tree(apps) == before_failing and admission.files_digest(folder) == second
        assert sorted(path.name for path in tmp_path.iterdir() if path.name.startswith(".erpclaw-demo-old-")) == []
        [row] = [r for r in _rows(demo_url, m.plugin_install) if r["name"] == NAME]
        assert row["artifact_digest"] == second

        earlier = dict(distribution=DISTRIBUTION, name=NAME, version=VERSION, manifest_digest=MANIFEST_DIGEST,
                       files_digest=admission.inspect_wheel(failing).files_digest, signature_id="",
                       approver="owner", approved_at=approvals[0]["approved_at"], card_key=str(uuid.uuid4()))
        held = make_engine(demo_url)  # the row an earlier add of the same files wrote
        try:
            with held.begin() as conn:
                conn.execute(m.app_approval.insert().values(**earlier))
        finally:
            held.dispose()
        code, out, err = _run(capsys, "add", str(failing))
        assert (code, err[-1]) == (1, WARNING) and err[-2].endswith("Nothing was changed."), err
        assert sorted(a["card_key"] for a in _rows(demo_url, m.app_approval)) == sorted(
            [a["card_key"] for a in approvals] + [earlier["card_key"]])  # the earlier row stays, no new one
        assert _tree(apps) == before_failing and admission.files_digest(folder) == second

        # When the row this add wrote cannot be taken away, and the old folder cannot come back, the words say
        # what stays, and no line says that nothing was changed.
        members[f"{NAME}/tips.py"] += b"\n# one more change\n"
        kept_wheel = build_wheel(tmp_path / "tip_jar_kept.whl", members.items())
        kept_digest = admission.inspect_wheel(kept_wheel).files_digest
        real_rmtree = shutil.rmtree

        def keeping(path, *args, **kwargs):  # the new folder stays in the way of the old one
            if Path(path) != folder:
                real_rmtree(path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(demo_books, "_disapprove", lambda owner_address, row: False)
            mp.setattr(demo_books.shutil, "rmtree", keeping)
            code, out, err = _run(capsys, "add", str(kept_wheel))
        [holder] = sorted(tmp_path.glob(f".erpclaw-demo-old-{DISTRIBUTION}-{VERSION}-*"))
        assert (code, out) == (1, []) and any("no_such_table_here" in line for line in err), err
        assert err[-3:] == [OLD_KEPT.format(folder=holder / "app"), APPROVAL_KEPT.format(version=VERSION), WARNING]
        assert "Nothing was changed." not in "\n".join(err)
        assert any(a["files_digest"] == kept_digest for a in _rows(demo_url, m.app_approval))
        real_rmtree(folder)  # put the books and the folder back as they were, for what follows
        (holder / "app").rename(folder)
        holder.rmdir()
        cleanup = make_engine(demo_url)
        try:
            with cleanup.begin() as conn:
                conn.execute(m.app_approval.delete().where(m.app_approval.c.files_digest == kept_digest))
        finally:
            cleanup.dispose()
        assert _tree(apps) == before_failing and admission.files_digest(folder) == second

        members = wheel_members()
        migration = f"{NAME}/migrations/versions/tip_jar_0001_tips.py"
        members[migration] += b"\n# changed after it ran\n"
        bad = build_wheel(tmp_path / "tip_jar_bad.whl", members.items())
        before = _tree(tmp_path)
        assert _run(capsys, "add", str(bad)) == (
            1, [], [MIGRATION.format(file="tip_jar_0001_tips.py"), WARNING])
        assert len(_rows(demo_url, m.app_approval)) == len(approvals) + 1
        assert admission.files_digest(folder) == second
        assert _tree(tmp_path) == before  # nothing new, in the apps folder or beside it
        assert sorted(path.name for path in apps.iterdir()) == [DISTRIBUTION]

        held = os.open(tmp_path, os.O_RDONLY)  # another add at work holds the apps folder: this one refuses
        try:
            fcntl.flock(held, fcntl.LOCK_EX)
            assert _run(capsys, "add", str(changed)) == (1, [], [BUSY, WARNING])
        finally:
            os.close(held)
        assert _tree(tmp_path) == before
        with monkeypatch.context() as mp:  # an apps folder that is not there yet: a refusal makes none
            mp.setenv("ERPCLAW_APPROVED_APPS", str(tmp_path / "fresh"))
            assert _run(capsys, "add", str(changed)) == (1, [], [NO_OLD_FOLDER.format(version=VERSION), WARNING])
            assert not (tmp_path / "fresh").exists()
            mp.setenv("ERPCLAW_APPROVED_APPS", str(tmp_path / "none" / "apps"))
            assert _run(capsys, "add", str(changed)) == (1, [], [NO_FOLDER, WARNING])
            assert not (tmp_path / "none").exists()
        assert _tree(tmp_path) == before
        moved = tmp_path / f".erpclaw-demo-old-{DISTRIBUTION}-{VERSION}-left" / "app"  # an earlier add was killed
        moved.parent.mkdir()
        folder.rename(moved)
        assert _run(capsys, "add", str(changed)) == (
            1, [], [MOVED.format(version=VERSION, folder=moved, target=folder) + NOTHING, WARNING])
        assert not folder.exists() and len(_rows(demo_url, m.app_approval)) == len(approvals) + 1
        assert NAME not in sys.modules

    # A request that names a manifest digest is checked as a signed one: an empty digest refuses, with the
    # words of a signed app, also when the request says that the app is not signed.
    staging_root = tmp_path / "staging"
    staging_root.mkdir()
    staged = admission._stage_wheel(admission.inspect_wheel(wheel), approved_apps=apps, staging_root=staging_root)
    request = {"staging": str(staged), "approved": [], "beside": [],
               "record": {"distribution": DISTRIBUTION, "name": NAME, "version": VERSION, "manifest_digest": "",
                          "files_digest": first, "signed": False}}
    proc = subprocess.run([sys.executable, "-I", "-B", "-m", "erpclaw_core.admission_child"],
                          input=json.dumps(request), capture_output=True, text=True, env=admission._child_env(),
                          timeout=120)
    assert json.loads(proc.stdout) == {
        "ok": False, "refusal": f"app {NAME}: its manifest does not match the digest the signing record names"}


def test_create_and_add_look_into_the_database_of_every_other_books_address(tmp_path, monkeypatch, capsys):
    """The owner login of the demo books may not open a database of real books on the same server, and
    ERPCLAW_OWNER_DATABASE_URL names those books. Only the database the command proved is left out, so create
    and add refuse with the neighbour words that name the real books: the database stays empty, then no apps
    folder, no approval row, and nothing of the app is read or imported."""
    apps = tmp_path / "apps"
    read = []
    real_inspect = admission.inspect_wheel

    def reading(path):
        read.append(path)
        return real_inspect(path)

    monkeypatch.setattr(admission, "inspect_wheel", reading)
    wheel = build_wheel(tmp_path / "tip_jar.whl")
    real_name = f"erpclaw_real_{secrets.token_hex(4)}"
    with _runtime_login() as login, _runtime_login("owner") as (owner_role, owner_password):
        with (_database(f"erpclaw_demo_{secrets.token_hex(4)}_test", owner_role) as demo_url,
              _database(real_name) as real_url):
            real = make_engine(real_url)
            try:
                create_own_books(real)
            finally:
                real.dispose()
            admin = _admin()
            with admin.connect() as conn:
                conn.exec_driver_sql(f'REVOKE CONNECT ON DATABASE "{real_name}" FROM PUBLIC')
            admin.dispose()
            owner_url = make_url(demo_url).set(username=owner_role, password=owner_password) \
                .render_as_string(hide_password=False)
            _use(monkeypatch, owner_url, login, apps)
            monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", real_url)

            assert _run(capsys, "create") == (1, [], [NEIGHBOUR.format(name=real_name) + NOTHING])
            assert _tables(demo_url) == []
            with monkeypatch.context() as mp:
                mp.delenv("ERPCLAW_OWNER_DATABASE_URL")
                assert _run(capsys, "create") == (0, [MADE], [])
            assert _run(capsys, "add", str(wheel)) == (
                1, [], [NEIGHBOUR.format(name=real_name) + NOTHING, WARNING])
            assert read == [] and not apps.exists()
            assert _rows(demo_url, m.app_approval) == []
            assert all(row["name"] != NAME for row in _rows(demo_url, m.plugin_install))
            assert NAME not in sys.modules


def test_only_the_proved_database_is_left_out_and_the_update_gets_no_other_owner_address(monkeypatch):
    """The look beside the books leaves out the database of the owner address only: every other books address
    of the process is looked at with nothing left out. The owner update process gets no
    ERPCLAW_OWNER_DATABASE_URL, unless it is the owner address itself."""
    owner_address = "postgresql+psycopg://owner@db.example/books"
    runtime = "postgresql+psycopg://runtime@db.example/books"
    other = "postgresql+psycopg://someone@db.example/other"
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", owner_address)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", runtime)
    monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", other)
    assert demo_books._owner_addresses(owner_address) == [
        (owner_address, None), (runtime, demo_books.NOTHING_LEFT_OUT), (other, demo_books.NOTHING_LEFT_OUT)]

    given = []

    def run(args, **kwargs):
        given.append(kwargs["env"])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(demo_books.subprocess, "run", run)
    assert demo_books._update(owner_address) == (0, [])
    assert "ERPCLAW_OWNER_DATABASE_URL" not in given[-1]
    assert (given[-1]["ERPCLAW_MIGRATION_URL"], given[-1]["ERPCLAW_DATABASE_URL"]) == (owner_address, runtime)
    monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", owner_address)
    demo_books._update(owner_address)
    assert given[-1]["ERPCLAW_OWNER_DATABASE_URL"] == owner_address
