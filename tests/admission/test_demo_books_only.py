"""An unsigned app runs only in books made as demo books, alone on their database server.

Books made as demo books carry an identity of their own kind from their first
second, and a backup and its restore keep it. Before unsigned code runs, the
other databases of the server are looked at: books there that are not demo
books refuse, and the app is never imported. A server whose demo books hold an
unsigned app takes no connector keys, and the key descriptor is never read.
"""

from __future__ import annotations

import os
import secrets
import sys
from contextlib import contextmanager
from importlib.metadata import entry_points as real_entry_points
from pathlib import Path

import pytest
from packaging.utils import canonicalize_name
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from approved import _cleanup_modules, engine_url, loading, other_url, plant_approval, plant_folder
from conftest import PG_URL
from erpclaw_core import admission, backup as bk, backup_reflect, demo_books, plugins, restore_upgrade
from erpclaw_core.db import DEMO_MARK, books_id, demo_from_birth, make_engine, owner
from erpclaw_core.manifest import build_record
from erpclaw_core.plugins import PluginRefused
from erpclaw_core.setup import create_own_books

from wheels import NAME

NEIGHBOUR = ("The database {name} on this database server holds books that are not demo books, or ERPClaw "
             "cannot look into it. An app that is not signed does not run on the same server. Put the demo books on a "
             "database server of their own.")
PICKS = ("The books address picks its database with service, dbname or database. Name the database in the address "
         "itself.")
UNSEEN = ("ERPClaw cannot see the other databases on this database server, so an app that is not signed does "
          "not run.")
NO_KEYS = ("These demo books hold an app that is not signed, so this server takes no connector keys. "
           "Start it without --connector-keys-fd.")


@contextmanager
def _database(name: str):
    """A new database on the test server, named as given, dropped afterwards; yields its URL."""
    admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                          poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        yield other_url(PG_URL, name)
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def _books(url: str, *, demo: bool) -> None:
    books = make_engine(url)
    try:
        create_own_books(books, demo=demo)
    finally:
        books.dispose()


def test_real_books_on_the_same_server_keep_an_unsigned_app_out(engine, tmp_path, monkeypatch, other_database):
    """Demo books with an unsigned app beside real books in another database of the same server: the load
    refuses, naming that database, and nothing of the app is imported. Beside demo books, and beside books in
    a database whose name ends in _test, the app loads. Databases that cannot be listed refuse too."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    demo = make_engine(other_database)
    try:
        create_own_books(demo, demo=True)
        plant_approval(demo, fields)
        with engine.connect() as conn:  # the test database beside it: books with the demo mark, not demo books
            assert DEMO_MARK in set(conn.execute(select(owner.c.mark)).scalars()) and not demo_from_birth(conn)

        real_name = f"erpclaw_real_{secrets.token_hex(4)}"
        with _database(real_name) as real_url:
            _books(real_url, demo=False)
            with pytest.raises(PluginRefused) as refused:
                with loading(monkeypatch, root, engine_url(demo), neighbours=True):
                    pass
            assert str(refused.value) == NEIGHBOUR.format(name=real_name)
            assert NAME not in sys.modules
            assert plugins.unsigned_loaded() is False

        with _database(f"erpclaw_demo_{secrets.token_hex(4)}") as demo_url:
            _books(demo_url, demo=True)
            with loading(monkeypatch, root, engine_url(demo), neighbours=True) as registry:
                assert NAME in registry.plugins
                assert plugins.unsigned_loaded() is True

        hidden = make_url(engine_url(demo)).update_query_dict({"service": "elsewhere"})
        with pytest.raises(demo_books.NeighbourRefused) as picks:
            demo_books.refuse_beside_real_books([(hidden.render_as_string(hide_password=False), None)])
        assert str(picks.value) == PICKS
        closed = make_url(engine_url(demo)).set(port=1)  # no server answers there: the list cannot be read
        with pytest.raises(demo_books.NeighbourRefused) as unseen:
            demo_books.refuse_beside_real_books([(closed.render_as_string(hide_password=False), None)])
        assert str(unseen.value) == UNSEEN
    finally:
        demo.dispose()


def test_a_restored_backup_keeps_whether_its_books_were_made_as_demo_books(engine, tmp_path, monkeypatch,
                                                                           other_database):
    """A backup of demo books restores into demo books with the same identity, and its pre-import check takes
    them as demo books. A backup of books with the demo mark written later restores into books that are still
    not demo books, and its pre-import check does not take them as demo books."""
    told = []
    real_set = admission.set_books_approvals

    def telling(approvals, marked, versions, *, server):
        told.append((marked, server[0] == PG_URL, server[1]))  # the address is compared, never shown
        real_set(approvals, marked, versions, server=server)

    monkeypatch.setattr(admission, "set_books_approvals", telling)
    demo = make_engine(other_database)
    try:
        create_own_books(demo, demo=True)
        for source, path, expected in ((demo, tmp_path / "demo", True), (engine, tmp_path / "marked", False)):
            with source.connect() as conn:
                source_id = books_id(conn)
                assert demo_from_birth(conn) is expected
            backup_reflect.backup(source, path)
            name = f"erpclaw_restored_{secrets.token_hex(4)}_test"
            told.clear()
            try:
                restore_upgrade.restore(path, bk.NewPostgresDatabase(PG_URL, name))
                assert told == [(expected, True, name)]
                restored = create_engine(make_url(PG_URL).set(database=name), poolclass=NullPool)
                try:
                    with restored.connect() as conn:
                        assert books_id(conn) == source_id
                        assert demo_from_birth(conn) is expected
                        assert DEMO_MARK in set(conn.execute(select(owner.c.mark)).scalars())
                finally:
                    restored.dispose()
            finally:
                admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                                      poolclass=NullPool)
                with admin.connect() as conn:
                    conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                admin.dispose()
    finally:
        demo.dispose()


def test_connector_keys_with_an_unsigned_app_refuse_before_the_load(tmp_path, monkeypatch, other_database):
    """Demo books that hold an unsigned app: a start with a key descriptor refuses with the one line before
    the plugins load, so the app is not imported, and the descriptor is never read. The same load without
    the keys imports the app."""
    from erpclaw_books_server import app as app_mod
    from erpclaw_books_server.settings import StartupRefused

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "connector_keys"))
    try:
        from keys_support import clean_books_env, key_entry, keys_document
    finally:
        sys.path.pop(0)

    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    demo = make_engine(other_database)
    folder = root.resolve()
    bundled = build_record().bundled
    bundled_eps = [ep for ep in real_entry_points(group=plugins.GROUP)
                   if ep.dist is not None and ep.dist.name and canonicalize_name(ep.dist.name) in bundled]
    document = keys_document(key_entry("payments", "stripe_restricted_key", "made-up-key-value"))
    read_fd, write_fd = os.pipe()
    os.write(write_fd, document)
    os.close(write_fd)
    try:
        create_own_books(demo, demo=True)
        plant_approval(demo, fields)
        clean_books_env(monkeypatch)
        monkeypatch.setattr(sys, "dont_write_bytecode", False)
        monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(folder))
        monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(demo))
        monkeypatch.setattr(plugins, "REGISTRY", plugins.Registry())
        monkeypatch.setattr(plugins, "_loaded", False)
        monkeypatch.setattr(plugins, "entry_points", lambda group: list(bundled_eps))
        monkeypatch.setattr(plugins, "_unsigned_loaded", False, raising=False)
        monkeypatch.setattr(plugins, "_verified_signatures", {}, raising=False)
        monkeypatch.setattr(plugins, "_verified_key_ids", {}, raising=False)
        monkeypatch.setattr(plugins, "_makers", {}, raising=False)
        monkeypatch.setattr(plugins, "_revoked_apps", {}, raising=False)
        monkeypatch.setattr(plugins, "_process_approvals", (), raising=False)
        monkeypatch.setattr(plugins, "_process_marked", False, raising=False)
        monkeypatch.setattr(demo_books, "refuse_beside_real_books", lambda addresses: None)

        with pytest.raises(StartupRefused) as refused:
            app_mod.prepare(for_start=True, connector_keys_fd=read_fd)
        assert str(refused.value) == NO_KEYS
        assert NAME not in sys.modules
        assert plugins.unsigned_loaded() is False
        assert os.read(read_fd, len(document) + 1) == document  # still all there: nothing read it

        assert NAME in plugins.load_plugins().plugins  # the same books and folder, without the keys
        assert plugins.unsigned_loaded() is True
    finally:
        os.close(read_fd)
        demo.dispose()
        _cleanup_modules(folder)


@contextmanager
def _login():
    """A login of its own, with no rights beyond those of PUBLIC; yields (name, password). Dropped afterwards."""
    role, password = f"erpclaw_look_{secrets.token_hex(4)}", secrets.token_hex(16)
    admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                          poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
    try:
        yield role, password
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = '{role}'")
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
        admin.dispose()


def test_a_closed_database_is_passed_over_and_an_unreadable_one_refuses(tmp_path, monkeypatch, other_database):
    """With a login of its own: real books in a database whose CONNECT this login does not hold are passed over,
    and the app loads. Books in a database that the login may open but whose tables it cannot read refuse,
    naming that database, and nothing of the app is imported."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    demo = make_engine(other_database)
    with _login() as (role, password):
        try:
            create_own_books(demo, demo=True)
            plant_approval(demo, fields)
            with demo.begin() as conn:  # the login reads its own demo books, as a runtime login does
                conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {role}")
                conn.exec_driver_sql(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {role}")
            own_url = make_url(other_database).set(username=role, password=password) \
                .render_as_string(hide_password=False)

            closed_name = f"erpclaw_closed_{secrets.token_hex(4)}"
            with _database(closed_name) as closed_url:
                _books(closed_url, demo=False)
                admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                                      poolclass=NullPool)
                with admin.connect() as conn:
                    conn.exec_driver_sql(f'REVOKE CONNECT ON DATABASE "{closed_name}" FROM PUBLIC')
                admin.dispose()
                with loading(monkeypatch, root, own_url, neighbours=True) as registry:
                    assert NAME in registry.plugins
                    assert plugins.unsigned_loaded() is True

                unread_name = f"erpclaw_unread_{secrets.token_hex(4)}"
                with _database(unread_name) as unread_url:
                    _books(unread_url, demo=True)  # demo books: only that they cannot be read refuses
                    with pytest.raises(PluginRefused) as refused:
                        with loading(monkeypatch, root, own_url, neighbours=True):
                            pass
                    assert str(refused.value) == NEIGHBOUR.format(name=unread_name)
                    assert NAME not in sys.modules
                    assert plugins.unsigned_loaded() is False
        finally:
            with demo.begin() as conn:
                conn.exec_driver_sql(f"DROP OWNED BY {role}")
            demo.dispose()


def test_a_restore_looks_at_the_server_of_its_target_before_an_unsigned_app_runs(tmp_path, monkeypatch,
                                                                                other_database):
    """A backup of demo books that holds an unsigned app, restored to a server that holds real books, in a
    process whose registry is not loaded yet: refused with the words that name the real books, before the
    app is imported, and nothing is restored. The process's own books address names those real books, so
    only the look at the target's server finds them."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    demo = make_engine(other_database)
    folder = root.resolve()
    bundled = build_record().bundled
    bundled_eps = [ep for ep in real_entry_points(group=plugins.GROUP)
                   if ep.dist is not None and ep.dist.name and canonicalize_name(ep.dist.name) in bundled]
    # A server address that names no database (`set` would keep it): the look opens the server's postgres.
    target = bk.NewPostgresDatabase(make_url(PG_URL)._replace(database=None).render_as_string(hide_password=False),
                                    f"erpclaw_restored_{secrets.token_hex(4)}_test")
    try:
        create_own_books(demo, demo=True)
        plant_approval(demo, fields)
        path = tmp_path / "demo"
        backup_reflect.backup(demo, path)
        real_name = f"erpclaw_real_{secrets.token_hex(4)}"
        with _database(real_name) as real_url:
            _books(real_url, demo=False)
            monkeypatch.setattr(sys, "dont_write_bytecode", False)
            monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(folder))
            monkeypatch.setenv("ERPCLAW_DATABASE_URL", real_url)
            monkeypatch.delenv("ERPCLAW_MIGRATION_URL", raising=False)
            monkeypatch.delenv("ERPCLAW_OWNER_DATABASE_URL", raising=False)
            monkeypatch.setattr(plugins, "REGISTRY", plugins.Registry())
            monkeypatch.setattr(plugins, "_loaded", False)
            monkeypatch.setattr(plugins, "entry_points", lambda group: list(bundled_eps))
            monkeypatch.setattr(plugins, "_unsigned_loaded", False, raising=False)
            monkeypatch.setattr(plugins, "_verified_signatures", {}, raising=False)
            monkeypatch.setattr(plugins, "_verified_key_ids", {}, raising=False)
            monkeypatch.setattr(plugins, "_makers", {}, raising=False)
            monkeypatch.setattr(plugins, "_revoked_apps", {}, raising=False)
            monkeypatch.setattr(plugins, "_process_approvals", (), raising=False)
            monkeypatch.setattr(plugins, "_process_marked", False, raising=False)
            with pytest.raises(PluginRefused) as refused:
                restore_upgrade.restore(path, target)
            assert str(refused.value) == NEIGHBOUR.format(name=real_name)
            assert NAME not in sys.modules
            assert plugins.unsigned_loaded() is False
            assert admission._books_override is None
            admin = create_engine(make_url(PG_URL).set(database="postgres"), poolclass=NullPool)
            try:
                with admin.connect() as conn:
                    assert conn.exec_driver_sql("SELECT count(*) FROM pg_database WHERE datname = %(n)s",
                                                {"n": target.name}).scalar_one() == 0
            finally:
                admin.dispose()
    finally:
        demo.dispose()
        _cleanup_modules(folder)
        admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                              poolclass=NullPool)
        with admin.connect() as conn:  # made only when the refusal fails
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{target.name}" WITH (FORCE)')
        admin.dispose()


def test_a_second_books_address_is_looked_at_with_its_own_database(tmp_path, monkeypatch):
    """Only the database of ERPCLAW_DATABASE_URL, the books the loader read, is left out. Real books that a
    second books address names, closed to the first login, refuse before the app is imported, and the words
    name them. Three addresses that name the same demo books, as a demo server holds them, pass."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, unsigned=True)
    with _login() as (role, password), _database(f"erpclaw_demo_{secrets.token_hex(4)}") as demo_url:
        demo = make_engine(demo_url)
        try:
            create_own_books(demo, demo=True)
            plant_approval(demo, fields)
            with demo.begin() as conn:  # the first login reads its own demo books, as a runtime login does
                conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {role}")
                conn.exec_driver_sql(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {role}")
            runtime_url = make_url(demo_url).set(username=role, password=password) \
                .render_as_string(hide_password=False)

            real_name = f"erpclaw_real_{secrets.token_hex(4)}"
            with _database(real_name) as real_url:
                _books(real_url, demo=False)
                admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT",
                                      poolclass=NullPool)
                with admin.connect() as conn:  # seen only through the second address
                    conn.exec_driver_sql(f'REVOKE CONNECT ON DATABASE "{real_name}" FROM PUBLIC')
                admin.dispose()
                monkeypatch.setenv("ERPCLAW_MIGRATION_URL", real_url)
                monkeypatch.delenv("ERPCLAW_OWNER_DATABASE_URL", raising=False)
                with pytest.raises(PluginRefused) as refused:
                    with loading(monkeypatch, root, runtime_url, neighbours=True):
                        pass
                assert str(refused.value) == NEIGHBOUR.format(name=real_name)
                assert NAME not in sys.modules
                assert plugins.unsigned_loaded() is False

            # The guide's set-up: the runtime, migration and owner addresses all name the demo books.
            monkeypatch.setenv("ERPCLAW_MIGRATION_URL", demo_url)
            monkeypatch.setenv("ERPCLAW_OWNER_DATABASE_URL", demo_url)
            with loading(monkeypatch, root, runtime_url, neighbours=True) as registry:
                assert NAME in registry.plugins
                assert plugins.unsigned_loaded() is True
        finally:
            with demo.begin() as conn:
                conn.exec_driver_sql(f"DROP OWNED BY {role}")
            demo.dispose()
