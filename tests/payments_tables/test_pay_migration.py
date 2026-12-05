"""The payments branch: its base on empty books and on books with the plugin off."""
from __future__ import annotations

import pytest
from sqlalchemy import inspect, text

from conftest import drop_everything, empty_books

TABLES = ("pay_setting", "pay_link", "pay_provider_state", "pay_finding")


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
    assert len(scripts) == 1
    script = scripts[0]
    assert (script.revision, script.down_revision) == ("payments_0001", None)
    assert set(script.branch_labels) == {"payments"}
    assert script.module.creates == TABLES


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
        assert "payments_0001" in _versions(engine)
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
        assert "payments_0001" in _versions(engine)
        with engine.begin() as conn:
            uninstall_plugin(conn, "payments")
        assert set(TABLES) <= set(inspect(engine).get_table_names())
        assert "payments_0001" in _versions(engine)
        install_plugin(engine, "payments")
        assert set(TABLES) <= set(inspect(engine).get_table_names())
        assert "payments_0001" in _versions(engine)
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
