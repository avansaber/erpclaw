"""The environment of a bun test run is built from an allow list.

Bun leaves passing tests out of its console text when some variables of its environment are set, and the runs
need those lines (they name the test that was running when a run is ended). Only the allowed
variables and the suite's own reach the run, so no variable of the parent can change what the console shows.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _opencode_tree import bun_environment  # noqa: E402


def _bun() -> str:
    for cand in (os.environ.get("BUN"), str(Path.home() / ".bun" / "bin" / "bun"), "bun"):
        if cand and (Path(cand).is_file() or cand == "bun"):
            return cand
    pytest.skip("bun is missing")


def test_a_bun_run_under_the_allow_list_prints_its_passing_tests(tmp_path):
    (tmp_path / "two.test.ts").write_text(
        'import { test } from "bun:test"\ntest("one", () => {})\ntest("two", () => {})\n', encoding="utf-8")
    r = subprocess.run([_bun(), "test", "./two.test.ts"], cwd=tmp_path, env=bun_environment({"TMPDIR": str(tmp_path)}),
                       capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "(pass) one" in out and "(pass) two" in out, out


def test_an_unlisted_variable_is_dropped_and_the_allowed_and_the_suites_own_arrive(monkeypatch):
    monkeypatch.setenv("BUN_SAMPLE_SETTING", "kept")
    monkeypatch.setenv("SAMPLE_UNLISTED_SETTING", "dropped")
    env = bun_environment({"SUITE_OWN": "1"})
    assert env["SUITE_OWN"] == "1" and env["BUN_SAMPLE_SETTING"] == "kept" and "PATH" in env
    assert "SAMPLE_UNLISTED_SETTING" not in env
