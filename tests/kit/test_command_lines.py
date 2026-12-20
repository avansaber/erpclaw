"""The command runs the new checks in number order, with the same line format.

Checks 3, 5, 6, 7 and 8 run after the first checks through the real command, in a fresh process on a database of
their own: `--only` selects them by number, and a failing new check reports `failed:` with its first problem.
(Owner: the core; level 3, the contract kit.)
"""
from __future__ import annotations

import os
import subprocess
import sys

from erpclaw_plugin_kit import check_books_rules, check_imports, check_migrations, check_no_money, check_refused_twice, check_switch

TITLE_3 = check_migrations.TITLE
TITLE_5 = check_books_rules.TITLE
TITLE_6 = check_no_money.TITLE
TITLE_7 = check_refused_twice.TITLE
TITLE_8 = check_switch.TITLE

PKG = '''\
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin


class _In(Input):
    pass


class _Add(Input):
    text: str


def _preview(ctx, inp):
    sh = Shown(ctx.currency)
    sh.title("A write")
    sh.book("Nothing posted.")
    return Preview(sh.card(), "t")


def _commit(ctx, inp, key):
    return Result("ok")


MANIFEST = Manifest(name="cmdtiny", version="1.0.0", publisher=PUBLISHER, distribution="cmdtiny-dist",
                    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
                    engine=">=0.0.1", after_core_revision="0001", depends={}, conflicts=[], owned_tables=[],
                    contracts={"cmdtiny_list": "read", "cmdtiny_add": "write"}, calls=[], slots={},
                    voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[])
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module",
                contracts=[Contract("cmdtiny_list", "cmdtiny", "read", "a read", _In,
                                    run=lambda ctx, inp: Result("ok")),
                           WriteContract("cmdtiny_add", "cmdtiny", "write", "a write", _Add,
                                         preview=_preview, commit=_commit,
                                         find_by_operation_key=lambda ctx, key: None,
                                         read_set=lambda ctx, inp: [], moves_money=True)])
'''


def run_kit(*args: str, url: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["ERPCLAW_PG_TEST_URL"] = url
    return subprocess.run([sys.executable, "-I", "-m", "erpclaw_plugin_kit", *args],
                          env=env, capture_output=True, text=True, timeout=300)


def test_only_runs_the_new_checks_and_marks_the_rest_not_run(other_database, tmp_path):
    (tmp_path / "cmdpkg.py").write_text(PKG, encoding="utf-8")
    proc = run_kit("--path", str(tmp_path), "--object", "cmdpkg:PLUGIN",
                   "--only", "3,5,6,7,8", url=other_database)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert proc.stdout.splitlines() == [
        "check 1, The manifest is valid; names carry the app's prefix; "
        "the contract version is one that the engine has: not run: not selected by --only",
        "check 2, The app loads with the core and its declared apps only: not run: not selected by --only",
        f"check 3, {TITLE_3}: passed",
        "check 4, Each write action has one scenario: not run: not selected by --only",
        f"check 5, {TITLE_5}: passed",
        f"check 6, {TITLE_6}: passed",
        f"check 7, {TITLE_7}: passed",
        f"check 8, {TITLE_8}: passed",
        f"check 9, {check_imports.TITLE}: not run: not selected by --only",
    ]


def test_a_failing_new_check_reports_failed_with_its_first_problem(other_database, tmp_path):
    (tmp_path / "cmdpkg.py").write_text(PKG, encoding="utf-8")
    scenarios = tmp_path / "cmd_scenarios.py"
    scenarios.write_text("KIT_SCENARIOS = {'cmdtiny_add': lambda engine: ({}, '')}\n"
                         "KIT_UPGRADES = []\n", encoding="utf-8")
    proc = run_kit("--path", str(tmp_path), "--object", "cmdpkg:PLUGIN",
                   "--scenarios", str(scenarios), url=other_database)
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr == ""
    lines = proc.stdout.splitlines()
    heads = [line for line in lines if line.startswith("check ")]
    assert [line.split(",")[0] for line in heads] == [f"check {n}" for n in range(1, 10)]
    failed_7 = next(line for line in heads if line.startswith(f"check 7, {TITLE_7}: failed: cmdtiny_add: "))
    assert "the proposal failed" in failed_7
