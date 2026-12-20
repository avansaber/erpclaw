"""The model matches the migrations, CHECKs included.

Fresh books migrated to every head (core first, then every plugin branch)
carry the same CHECK, UNIQUE, FOREIGN KEY and PRIMARY KEY constraints as the
same tables made from the model, compared by PostgreSQL's own constraint
text (`pg_get_constraintdef`), by table and constraint name, for every table
of the model. Six foreign-key renames stay open (core `models.py`):
the test holds them as a named list and fails on any difference not in the
list, and on a listed one that is gone.
"""
from __future__ import annotations

import pytest

import secrets

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

# Six renames in core models.py: the migration names the constraint,
# the model leaves it unnamed, so PostgreSQL gives it its default name. Each
# entry holds the table, the migrated constraint name, the model's default
# name, both pg_get_constraintdef texts, and the change that added it.
KNOWN = []


def _new_database(base_url: str, tag: str) -> tuple[str, str]:
    name = f"erpclaw_model_{tag}_{secrets.token_hex(4)}_test"
    admin = create_engine(base_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    finally:
        admin.dispose()
    return name, make_url(base_url).set(database=name).render_as_string(hide_password=False)


def _drop_database(base_url: str, name: str) -> None:
    admin = create_engine(base_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        admin.dispose()


def _constraint_defs(conn, tables: set[str]) -> dict[tuple[str, str], tuple[str, str]]:
    rows = conn.execute(text(
        "SELECT c.relname, con.conname, con.contype, pg_get_constraintdef(con.oid) "
        "FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND con.contype IN ('c', 'u', 'f', 'p')")).all()
    return {(r[0], r[1]): (r[2], r[3]) for r in rows if r[0] in tables}


@pytest.mark.postgres_only(reason="migration history")
def test_migrated_constraints_match_the_models():
    import erpclaw_sales  # noqa: F401  (every plugin's tables, as conftest does)
    from erpclaw_core import outbox  # noqa: F401
    from erpclaw_core.db import metadata
    from erpclaw_core.migrate import CORE_VERSIONS, config
    from erpclaw_core.plugins import REGISTRY, load_plugins

    from alembic import command
    from conftest import PG_URL

    load_plugins()
    tables = set(metadata.tables)
    assert tables, "the model holds no tables"
    assert len(KNOWN) == 0, f"the known list was emptied, found {len(KNOWN)}"

    mig_name, mig_url = _new_database(PG_URL, "mig")
    mod_name, mod_url = _new_database(PG_URL, "mod")
    try:
        # Fresh books to every head: core first (every branch at once fails
        # at tax_0001, no company yet), then each plugin branch to its head.
        mig_eng = create_engine(mig_url, poolclass=NullPool)
        try:
            with mig_eng.begin() as conn:
                command.upgrade(config(conn, locations=[CORE_VERSIONS]), "head")
            for plugin_name in REGISTRY.order:
                if not REGISTRY.plugins[plugin_name].migrations:
                    continue
                with mig_eng.begin() as conn:
                    command.upgrade(config(conn), f"{plugin_name}@head")
            with mig_eng.connect() as conn:
                migrated = _constraint_defs(conn, tables)
        finally:
            mig_eng.dispose()

        # The same tables from the model, one by one until none is left
        # (metadata.create_all stops at tax_rate's cross-plugin reference).
        mod_eng = create_engine(mod_url, poolclass=NullPool)
        try:
            remaining = dict(metadata.tables)
            for _ in range(len(remaining) + 5):
                if not remaining:
                    break
                progressed = []
                for tname, table in list(remaining.items()):
                    try:
                        with mod_eng.begin() as conn:
                            table.create(conn, checkfirst=True)
                    except Exception:
                        continue
                    progressed.append(tname)
                    del remaining[tname]
                if not progressed:
                    break
            assert not remaining, f"model tables left unmade: {sorted(remaining)}"
            with mod_eng.connect() as conn:
                model = _constraint_defs(conn, tables)
        finally:
            mod_eng.dispose()

        # Every CHECK, UNIQUE, FOREIGN KEY and PRIMARY KEY, by table and name.
        gone, unexpected = [], []
        covered: set[tuple[str, str]] = set()
        for entry in KNOWN:
            table, mig_key = entry["table"], (entry["table"], entry["constraint"])
            mod_key = (entry["table"], entry["model_constraint"])
            if mig_key == mod_key:
                mig_entry, mod_entry = migrated.get(mig_key), model.get(mig_key)
                if (mig_entry is not None and mod_entry is not None
                        and mig_entry[1] == entry["migrated_text"]
                        and mod_entry[1] == entry["model_text"] and mig_entry != mod_entry):
                    covered.add(mig_key)
                else:
                    gone.append(f"{table}.{entry['constraint']}: listed texts no longer differ "
                                f"(migrated={migrated.get(mig_key)!r} model={model.get(mig_key)!r})")
                continue
            mig_entry, mod_entry = migrated.get(mig_key), model.get(mod_key)
            mig_hit = (mig_entry is not None and mig_entry[1] == entry["migrated_text"]
                       and mig_key not in model)
            mod_hit = (mod_entry is not None and mod_entry[1] == entry["model_text"]
                       and mod_key not in migrated)
            if mig_hit and mod_hit:
                covered.add(mig_key)
                covered.add(mod_key)
            else:
                gone.append(f"{table}.{entry['constraint']} (model {entry['model_constraint']}): "
                            f"migrated={migrated.get(mig_key)!r} model={model.get(mod_key)!r}")
        for key in sorted(set(migrated) | set(model)):
            if key in covered:
                continue
            if migrated.get(key) != model.get(key):
                unexpected.append(f"{key[0]}.{key[1]}: migrated={migrated.get(key)!r} "
                                  f"model={model.get(key)!r}")
        assert not gone, "listed differences gone (the list was emptied):\n" + "\n".join(gone)
        assert not unexpected, "constraint differences not in the known list:\n" + "\n".join(unexpected)
    finally:
        _drop_database(PG_URL, mig_name)
        _drop_database(PG_URL, mod_name)
