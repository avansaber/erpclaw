"""The payments branch: its base on empty books and on books with the plugin off."""
from __future__ import annotations

import pytest
from sqlalchemy import inspect, text

from conftest import drop_everything, empty_books

TABLES = ("pay_setting", "pay_link", "pay_provider_state", "pay_finding")
# The branch's head. Its base makes the four tables; the revisions after it (the Stripe results staged at the old
# scale, closed with words; the kind of a posted payout that failed; the state of a link closed by its own card;
# the undone state) make none, so the books' version row names the head, not the base.
HEAD = "payments_0005"


@pytest.fixture(scope="module", autouse=True)
def _tables():
    from pay_support import drop_tables, ensure_tables

    ensure_tables()
    yield
    drop_tables()


def _versions(engine) -> set[str]:
    with engine.connect() as conn:
        return set(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())


def test_branch_base_lists_four_tables():
    from erpclaw_core.migrate import branch_scripts
    from pay_support import versions_dir

    scripts = branch_scripts(versions_dir())
    assert [(s.revision, s.down_revision) for s in scripts] == [
        (HEAD, "payments_0004"), ("payments_0004", "payments_0003"), ("payments_0003", "payments_0002"),
        ("payments_0002", "payments_0001"), ("payments_0001", None)]
    script = scripts[-1]
    assert set(script.branch_labels) == {"payments"}
    assert script.module.creates == TABLES
    assert [s.module.creates for s in scripts[:-1]] == [(), (), (), ()]


@pytest.mark.postgres_only("migration history")
def test_migration_on_empty_books_makes_four_tables():
    from erpclaw_core.migrate import upgrade
    from pay_support import upgrade_payments

    engine = empty_books()
    try:
        with engine.begin() as conn:
            upgrade(conn)
            upgrade_payments(conn)
        names = set(inspect(engine).get_table_names())
        assert set(TABLES) <= names
        assert HEAD in _versions(engine)
        with engine.connect() as conn:
            for name in TABLES:
                assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar_one() == 0
    finally:
        drop_everything(engine)
        engine.dispose()


def test_new_books_install_payments_and_a_switch_off_and_on_keeps_tables():
    from erpclaw_core import setup
    from erpclaw_core.plugins import install_plugin, uninstall_plugin

    engine = empty_books()
    try:
        setup.create_company(engine, "Switched Co")
        assert set(TABLES) <= set(inspect(engine).get_table_names())
        assert HEAD in _versions(engine)
        with engine.begin() as conn:
            uninstall_plugin(conn, "payments")
        assert set(TABLES) <= set(inspect(engine).get_table_names())
        assert HEAD in _versions(engine)
        install_plugin(engine, "payments")
        assert set(TABLES) <= set(inspect(engine).get_table_names())
        assert HEAD in _versions(engine)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT status FROM plugin_install WHERE name = 'payments'")).scalar_one() == \
                "installed"
    finally:
        drop_everything(engine)
        engine.dispose()


def test_physical_column_order_matches_model_order():
    from sqlalchemy import MetaData

    from erpclaw_core import setup
    from erpclaw_core.db import metadata
    from pay_support import upgrade_payments

    engine = empty_books()
    try:
        setup.create_company(engine, "Ordered Co")
        with engine.begin() as conn:
            upgrade_payments(conn)
        reflected = MetaData()
        reflected.reflect(bind=engine)
        for name in TABLES:
            assert [c.name for c in reflected.tables[name].columns] == [
                c.name for c in metadata.tables[name].columns], name
    finally:
        drop_everything(engine)
        engine.dispose()
