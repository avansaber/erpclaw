"""The bank_feeds branch: one labelled base creating the three tables; it runs on empty books."""
from __future__ import annotations

from sqlalchemy import inspect

import erpclaw_bank_feeds  # noqa: F401  (registers the tables)
from erpclaw_core import backup_reflect as br
from erpclaw_core.db import make_engine, metadata
from erpclaw_core.migrate import applied_revisions, branch_scripts, core_head, upgrade

from feeds_support import TABLES, VERSIONS, run_branch


def test_branch_is_one_labelled_base_creating_the_three_tables():
    scripts = branch_scripts(VERSIONS)
    assert [sc.revision for sc in scripts] == ["bank_feeds_0001"]
    only = scripts[0]
    assert only.down_revision is None
    assert set(only.branch_labels) == {"bank_feeds"}
    assert not only.dependencies
    assert only.module.creates == TABLES


def test_migration_makes_the_tables_on_empty_books(other_database):
    engine = make_engine(other_database)
    try:
        with engine.begin() as conn:
            upgrade(conn, core_head())
            run_branch(conn)
        with engine.connect() as conn:
            assert "bank_feeds_0001" in applied_revisions(conn)
            names = set(inspect(conn).get_table_names())
            assert set(TABLES) <= names
            for name in TABLES:
                ordinal = [c["name"] for c in inspect(conn).get_columns(name)]
                assert ordinal == [c.name for c in metadata.tables[name].columns], name
    finally:
        engine.dispose()


def test_the_backup_format_needs_no_exception_for_the_new_tables():
    assert set(TABLES) & set(br.FORMAT_KEY_ORDER) == set()
