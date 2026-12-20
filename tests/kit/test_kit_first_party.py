"""The kit against our own plugins: check 1 here, check 2 alone in fresh processes.

Owner: core. Level: 3 (the contract kit).
"""
from __future__ import annotations

import os
import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest

from erpclaw_core.plugins import REGISTRY, load_plugins

from erpclaw_plugin_kit import check_alone, check_manifest
from erpclaw_plugin_kit.target import Target

WORKERS = 8


def pytest_generate_tests(metafunc):
    if "plugin_name" in metafunc.fixturenames:
        load_plugins()
        metafunc.parametrize("plugin_name", [n for n in REGISTRY.order if n != "core"])


def test_check_1_passes_for_every_first_party_plugin(plugin_name):
    target = Target(REGISTRY.plugins[plugin_name], {}, [], True, None)
    assert check_manifest.run(target, None) == []


@pytest.fixture(scope="module")
def kit_databases():
    """One scratch `_test` database per first-party plugin, removed afterwards."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    load_plugins()
    names = [n for n in REGISTRY.order if n != "core"]
    base = os.environ["ERPCLAW_PG_TEST_URL"]
    admin = create_engine(base, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    made = [f"erpclaw_kit_{secrets.token_hex(4)}_test" for _ in names]
    with admin.connect() as conn:
        for name in made:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        yield {plugin: make_url(base).set(database=db).render_as_string(hide_password=False)
               for plugin, db in zip(names, made)}
    finally:
        with admin.connect() as conn:
            for name in made:
                conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


@pytest.mark.postgres_only(reason="created databases")
def test_check_2_passes_for_every_first_party_plugin_alone(kit_databases):
    def one(plugin):
        return plugin, check_alone.in_subprocess(plugin, kit_databases[plugin])

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        failed = {p: problems for p, problems in pool.map(one, sorted(kit_databases)) if problems}
    assert not failed, "\n".join(f"{p}: {problems[0]}" for p, problems in sorted(failed.items()))
