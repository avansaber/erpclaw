"""The kit command: exits, refusals, options, and the line format.

Owner: core. Level: 3 (the contract kit).
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from erpclaw_core.plugins import REGISTRY, load_plugins

TITLE_1 = "The manifest is valid; names carry the app's prefix; the contract version is one that the engine has"
TITLE_2 = "The app loads with the core and its declared apps only"
TITLE_3 = ("Its migrations run from nothing to the head, touch only its own tables, and upgrade the books of each "
           "released version with their data")
TITLE_4 = "Each write action has one scenario"
TITLE_5 = ("For each scenario, through the card: the posting balances, the chain is whole, the trial balance is zero, "
           "and only the app's tables and its declared services changed")
TITLE_6 = 'A write that says "no money" changes no money table'
TITLE_7 = "A refused card changes nothing; the same card approved two times posts one time"
TITLE_8 = "Switch off and on with data: the books open, the tools go and come back, no table is dropped"
TITLE_9 = "The app uses published core helpers and names only core tables and its own tables"


def run_kit(*args: str, url: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if url is not None:
        env["ERPCLAW_PG_TEST_URL"] = url
    return subprocess.run([sys.executable, "-I", "-m", "erpclaw_plugin_kit", *args],
                          env=env, capture_output=True, text=True, timeout=300)


def chart_writes() -> list[str]:
    load_plugins()
    return sorted(c.name for c in REGISTRY.plugins["chart"].contracts if c.effect != "read")


def test_exit_1_and_the_line_format(other_database):
    writes = chart_writes()
    assert writes
    proc = run_kit("--plugin", "chart", "--only", "1,2,3,4,5,6,7,8", url=other_database)
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert proc.stdout.splitlines() == [
        f"check 1, {TITLE_1}: passed",
        f"check 2, {TITLE_2}: passed",
        f"check 3, {TITLE_3}: passed",
        f"check 4, {TITLE_4}: failed: write action {writes[0]} has no scenario",
        f"check 5, {TITLE_5}: passed",
        f"check 6, {TITLE_6}: passed",
        f"check 7, {TITLE_7}: passed",
        f"check 8, {TITLE_8}: passed",
        f"check 9, {TITLE_9}: not run: not selected by --only",
    ]


def test_only_runs_its_checks_and_marks_the_rest_not_run(other_database):
    proc = run_kit("--plugin", "chart", "--only", "1,2", url=other_database)
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout.splitlines() == [
        f"check 1, {TITLE_1}: passed",
        f"check 2, {TITLE_2}: passed",
        f"check 3, {TITLE_3}: not run: not selected by --only",
        f"check 4, {TITLE_4}: not run: not selected by --only",
        f"check 5, {TITLE_5}: not run: not selected by --only",
        f"check 6, {TITLE_6}: not run: not selected by --only",
        f"check 7, {TITLE_7}: not run: not selected by --only",
        f"check 8, {TITLE_8}: not run: not selected by --only",
        f"check 9, {TITLE_9}: not run: not selected by --only",
    ]


def test_a_scenarios_file_covers_the_writes(other_database, tmp_path):
    scenarios = tmp_path / "chart_scenarios.py"
    scenarios.write_text("KIT_SCENARIOS = {\n" + "".join(
        f"    {w!r}: lambda engine: ({{}}, []),\n" for w in chart_writes()
    ) + "}\nKIT_UPGRADES = []\n", encoding="utf-8")
    proc = run_kit("--plugin", "chart", "--scenarios", str(scenarios), "--only", "1,2,4", url=other_database)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        f"check 1, {TITLE_1}: passed",
        f"check 2, {TITLE_2}: passed",
        f"check 3, {TITLE_3}: not run: not selected by --only",
        f"check 4, {TITLE_4}: passed",
        f"check 5, {TITLE_5}: not run: not selected by --only",
        f"check 6, {TITLE_6}: not run: not selected by --only",
        f"check 7, {TITLE_7}: not run: not selected by --only",
        f"check 8, {TITLE_8}: not run: not selected by --only",
        f"check 9, {TITLE_9}: not run: not selected by --only",
    ]


def _usage(proc: subprocess.CompletedProcess) -> str:
    assert proc.returncode == 2
    assert proc.stdout == ""
    lines = proc.stderr.splitlines()
    assert len(lines) == 1
    return lines[0]


def test_exit_2_for_usage_errors(other_database):
    assert _usage(run_kit(url=other_database)).startswith("erpclaw-plugin-kit: ")
    assert "--path and --object go together" in _usage(
        run_kit("--path", "/tmp", url=other_database))
    assert "unknown check" in _usage(run_kit("--plugin", "chart", "--only", "10", url=other_database))
    assert "--only takes check numbers" in _usage(
        run_kit("--plugin", "chart", "--only", "x", url=other_database))
    assert "no installed app called nosuch" in _usage(
        run_kit("--plugin", "nosuch", url=other_database))


def test_exit_2_for_a_database_whose_name_does_not_end_in_test(other_database):
    from sqlalchemy.engine import make_url

    url = make_url(other_database).set(database="erpclaw_kit_keep").render_as_string(hide_password=False)
    line = _usage(run_kit("--plugin", "chart", "--database-url", url))
    assert "must end in _test" in line


@pytest.mark.postgres_only("created databases")
def test_a_refused_database_is_not_dropped():
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    base = os.environ["ERPCLAW_PG_TEST_URL"]
    from sqlalchemy.engine import make_url

    kept = make_url(base).set(database="erpclaw_kit_keep").render_as_string(hide_password=False)
    admin = create_engine(base, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql('DROP DATABASE IF EXISTS "erpclaw_kit_keep" WITH (FORCE)')
            conn.exec_driver_sql('CREATE DATABASE "erpclaw_kit_keep"')
        kept_eng = create_engine(kept, poolclass=NullPool)
        try:
            with kept_eng.begin() as conn:
                conn.exec_driver_sql("CREATE TABLE kit_marker (id integer PRIMARY KEY)")
        finally:
            kept_eng.dispose()
        proc = run_kit("--plugin", "chart", "--database-url", kept)
        assert proc.returncode == 2
        kept_eng = create_engine(kept, poolclass=NullPool)
        try:
            with kept_eng.connect() as conn:
                assert conn.exec_driver_sql(
                    "SELECT count(*) FROM kit_marker").scalar() == 0
        finally:
            kept_eng.dispose()
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql('DROP DATABASE IF EXISTS "erpclaw_kit_keep" WITH (FORCE)')
        admin.dispose()


TINY_PKG = '''\
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin


class _In(Input):
    pass


MANIFEST = Manifest(name="tiny", version="1.0.0", publisher=PUBLISHER, distribution="tiny-dist",
                    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                    engine=">=0.0.1", after_core_revision="0001", depends={}, conflicts=[], owned_tables=[],
                    contracts={"tiny_list": "read"}, calls=[], slots={}, voucher_types=[],
                    capabilities=Capabilities(network=[], files=[]), metrics=[])
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[Contract("tiny_list", "tiny", "read", "a read", _In,
                                    run=lambda ctx, inp: Result("ok"))])
'''


def test_a_plugin_from_a_folder_passes_alone(other_database, tmp_path):
    source = tmp_path / "tinypkg.py"
    source.write_text(TINY_PKG, encoding="utf-8")
    proc = run_kit("--path", str(tmp_path), "--object", "tinypkg:PLUGIN", url=other_database)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        f"check 1, {TITLE_1}: passed",
        f"check 2, {TITLE_2}: passed",
        f"check 3, {TITLE_3}: passed",
        f"check 4, {TITLE_4}: passed",
        f"check 5, {TITLE_5}: passed",
        f"check 6, {TITLE_6}: passed",
        f"check 7, {TITLE_7}: passed",
        f"check 8, {TITLE_8}: passed",
        f"check 9, {TITLE_9}: passed",
    ]
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    eng = create_engine(other_database, poolclass=NullPool)
    try:
        with eng.connect() as conn:
            rows = {r[0]: r[1] for r in
                    conn.exec_driver_sql("SELECT name, status FROM plugin_install")}
    finally:
        eng.dispose()
    assert rows == {"tiny": "installed"}

    source.write_text(TINY_PKG + """
from erpclaw_core.contracts import _inline_refs
from erpclaw_core.db import metadata

def read():
    return metadata.tables.get("tax_rate")
""", encoding="utf-8")
    proc = run_kit("--path", str(tmp_path), "--object", "tinypkg:PLUGIN", "--only", "9", url=other_database)
    assert proc.returncode == 1, proc.stderr
    findings = proc.stdout.splitlines()[8:]
    assert len(findings) == 2
    assert all(line.startswith(f"check 9, {TITLE_9}: failed: tinypkg.py:") for line in findings)
    assert "erpclaw_core.contracts._inline_refs" in findings[0]
    assert "tax_rate" in findings[1]


def test_a_folder_plugin_loads_with_its_declared_dependency(other_database, tmp_path):
    source = tmp_path / "tinypkg.py"
    source.write_text(TINY_PKG.replace("depends={}", "depends={'chart': '>=0.0.1'}"), encoding="utf-8")
    proc = run_kit("--path", str(tmp_path), "--object", "tinypkg:PLUGIN", url=other_database)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.splitlines() == [
        f"check 1, {TITLE_1}: passed",
        f"check 2, {TITLE_2}: passed",
        f"check 3, {TITLE_3}: passed",
        f"check 4, {TITLE_4}: passed",
        f"check 5, {TITLE_5}: passed",
        f"check 6, {TITLE_6}: passed",
        f"check 7, {TITLE_7}: passed",
        f"check 8, {TITLE_8}: passed",
        f"check 9, {TITLE_9}: passed",
    ]
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    eng = create_engine(other_database, poolclass=NullPool)
    try:
        with eng.connect() as conn:
            rows = {r[0]: r[1] for r in
                    conn.exec_driver_sql("SELECT name, status FROM plugin_install")}
    finally:
        eng.dispose()
    assert rows == {"chart": "installed", "tiny": "installed"}


def test_load_alone_usage_errors(tmp_path):
    from erpclaw_plugin_kit.target import load_alone

    with pytest.raises(ValueError, match="not both"):
        load_alone(name="chart", path=str(tmp_path), obj="m:P")
    with pytest.raises(ValueError, match="an app name or a folder"):
        load_alone()
    with pytest.raises(ValueError, match="an app name or a folder"):
        load_alone(path=str(tmp_path))
    with pytest.raises(ValueError, match="MODULE:ATTR"):
        load_alone(path=str(tmp_path), obj="nocolon")


@pytest.fixture
def tiny_package(tmp_path, monkeypatch):
    """The folder plugin as a package `tinypkg` in its own folder, loaded in this process
    with the registry's fill recorded instead of done; its modules leave afterwards."""
    from erpclaw_plugin_kit import target as target_mod

    pkg = tmp_path / "tinypkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(TINY_PKG, encoding="utf-8")
    filled = []
    monkeypatch.setattr(target_mod, "load_only", filled.append)
    monkeypatch.syspath_prepend(str(tmp_path.resolve()))
    yield pkg, filled
    for mod in [m for m in sys.modules if m == "tinypkg" or m.startswith("tinypkg.")]:
        del sys.modules[mod]


def test_module_scenarios_are_found(tiny_package, tmp_path):
    from erpclaw_plugin_kit.target import load_alone

    pkg, filled = tiny_package
    (pkg / "kit_scenarios.py").write_text(
        "KIT_SCENARIOS = {'tiny_add': lambda engine: ({}, [])}\n"
        "KIT_UPGRADES = [('rev1', lambda engine: None)]\n", encoding="utf-8")
    target = load_alone(path=str(tmp_path), obj="tinypkg:PLUGIN")
    assert target.load_error is None and target.scenarios_error is None
    assert target.loaded_alone
    assert target.plugin.name == "tiny"
    assert set(target.scenarios) == {"tiny_add"}
    assert [rev for rev, _ in target.upgrades] == ["rev1"]
    assert [[p.name for p in found] for found in filled] == [["tiny"]]
    assert target.plugin.artifact_digest and target.plugin.migrations is None


def test_no_scenarios_module_means_no_scenarios(tiny_package, tmp_path):
    from erpclaw_plugin_kit.target import load_alone

    target = load_alone(path=str(tmp_path), obj="tinypkg:PLUGIN")
    assert (target.scenarios, target.upgrades, target.scenarios_error) == ({}, [], None)


@pytest.mark.parametrize("body, problem", [
    ("from tinypkg import gone\n", "tinypkg.kit_scenarios does not load: ImportError: cannot import name 'gone'"),
    ("import tiny_nowhere\n", "tinypkg.kit_scenarios does not load: ModuleNotFoundError: No module named 'tiny_nowhere'"),
    ("KIT_SCENARIOS = 1 / 0\n", "tinypkg.kit_scenarios does not load: ZeroDivisionError: division by zero"),
    ("KIT_SCENARIOS = []\n", "tinypkg.kit_scenarios: KIT_SCENARIOS is not a mapping of action names to functions"),
])
def test_a_scenarios_module_that_does_not_load_is_one_line(tiny_package, tmp_path, body, problem):
    from erpclaw_plugin_kit.target import load_alone

    pkg, filled = tiny_package
    (pkg / "kit_scenarios.py").write_text(body, encoding="utf-8")
    target = load_alone(path=str(tmp_path), obj="tinypkg:PLUGIN")
    assert target.load_error is None and target.loaded_alone
    assert target.scenarios_error.startswith(problem)
    assert "\n" not in target.scenarios_error


@pytest.mark.parametrize("obj, problem", [
    ("tinypkg:NOTHING", "tinypkg:NOTHING from {path} failed to load: AttributeError"),
    ("tiny_nowhere:PLUGIN", "tiny_nowhere:PLUGIN from {path} failed to load: ModuleNotFoundError"),
    ("tinypkg:MANIFEST", "tinypkg:MANIFEST from {path} is not a Plugin object with a manifest"),
])
def test_a_folder_object_that_is_no_plugin_is_a_refused_load(tiny_package, tmp_path, obj, problem):
    from erpclaw_plugin_kit.target import load_alone

    _, filled = tiny_package
    target = load_alone(path=str(tmp_path), obj=obj)
    assert target.plugin is None and not target.loaded_alone
    assert target.load_error.startswith(problem.format(path=tmp_path))
    assert filled == []


def test_a_broken_scenarios_module_fails_check_4_on_the_command(other_database, tmp_path):
    pkg = tmp_path / "tinypkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(TINY_PKG, encoding="utf-8")
    (pkg / "kit_scenarios.py").write_text("from tinypkg import gone\n", encoding="utf-8")
    proc = run_kit("--path", str(tmp_path), "--object", "tinypkg:PLUGIN", url=other_database)
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr == ""
    lines = proc.stdout.splitlines()
    assert lines[:2] == [f"check 1, {TITLE_1}: passed", f"check 2, {TITLE_2}: passed"]
    assert lines[2] == f"check 3, {TITLE_3}: passed"
    assert lines[3].startswith(f"check 4, {TITLE_4}: failed: tinypkg.kit_scenarios does not load: ImportError: ")
    for line, (number, title) in zip(lines[4:], [(5, TITLE_5), (6, TITLE_6), (7, TITLE_7), (8, TITLE_8)]):
        assert line.startswith(
            f"check {number}, {title}: failed: tinypkg.kit_scenarios does not load: ImportError: ")
    assert lines[8:] == [f"check 9, {TITLE_9}: passed"]


def test_a_folder_object_that_is_no_plugin_exits_2(other_database, tmp_path):
    (tmp_path / "tinypkg.py").write_text(TINY_PKG, encoding="utf-8")
    line = _usage(run_kit("--path", str(tmp_path), "--object", "tinypkg:MANIFEST", url=other_database))
    assert line == f"erpclaw-plugin-kit: tinypkg:MANIFEST from {tmp_path} is not a Plugin object with a manifest"


def test_a_malformed_scenarios_file_raises(tmp_path):
    from erpclaw_plugin_kit.target import load_scenarios_file

    bad = tmp_path / "bad_scenarios.py"
    bad.write_text("KIT_SCENARIOS = ['not', 'a', 'mapping']\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a mapping"):
        load_scenarios_file(str(bad))
