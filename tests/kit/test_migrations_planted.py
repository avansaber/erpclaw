"""Check 3 on planted branches: one that passes, one for each way to fail, and the pass lines.

A plugin with no branch passes with the words "no tables"; with no upgrade case, the line says "no upgrade case".
(Owner: the core; level 3, the contract kit.)
"""
from __future__ import annotations

import pytest

from pathlib import Path

from sqlalchemy import text

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_plugin_kit import check_migrations
from erpclaw_plugin_kit.target import Target
from test_plugins import plug  # tests/ is on the path

load_plugins()

BRANCHES = Path(__file__).resolve().parent / "branches"


def _target(name: str, upgrades: list | None = None) -> Target:
    plugin = plug(name, owned_tables=[f"{name}_doc"], migrations=BRANCHES / name / "versions")
    return Target(plugin=plugin, scenarios={}, upgrades=list(upgrades or []), loaded_alone=False)


def _write_case(table: str, row: str):
    def write(engine) -> None:
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO {table} (id) VALUES (:row)"), {"row": row})

    return write


@pytest.mark.postgres_only(reason="PostgreSQL catalogs")
def test_check_3_passes_a_branch_that_runs_clean_from_nothing_to_the_head(engine):
    target = _target("migpass", [("migpass_0001", _write_case("migpass_doc", "case-1"))])
    assert check_migrations.run(target, engine) == []
    assert check_migrations.passed_note(target, engine) is None


@pytest.mark.postgres_only(reason="PostgreSQL catalogs")
def test_check_3_passes_with_no_upgrade_case_when_there_is_none(engine):
    target = _target("migpass")
    assert check_migrations.run(target, engine) == []
    assert check_migrations.passed_note(target, engine) == "no upgrade case"


def test_check_3_passes_with_no_tables_when_there_is_no_branch(engine):
    name = next(n for n in REGISTRY.order if n != "core" and not REGISTRY.plugins[n].migrations)
    target = Target(plugin=REGISTRY.plugins[name], scenarios={}, upgrades=[], loaded_alone=False)
    assert check_migrations.run(target, engine) == []
    assert check_migrations.passed_note(target, engine) == "no tables"


@pytest.mark.postgres_only(reason="PostgreSQL catalogs")
def test_check_3_names_a_revision_that_changes_a_core_table(engine):
    problems = check_migrations.run(_target("migcore"), engine)
    assert any("party" in p for p in problems), problems


@pytest.mark.postgres_only(reason="PostgreSQL catalogs")
def test_check_3_names_an_upgrade_case_whose_rows_are_gone_at_the_head(engine):
    target = _target("migvanish", [("migvanish_0001", _write_case("migvanish_doc", "case-1"))])
    problems = check_migrations.run(target, engine)
    assert any("lost rows" in p for p in problems), problems
