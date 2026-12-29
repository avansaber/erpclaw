"""Working trees of the pinned opencode source for the chatside tests.

Each tree is a ``git clone --shared`` of the source folder at the pinned
commit, with the given patches applied on top. The clone reads the
source's objects through alternates, so the new tree holds only its own
checkout and nothing is written into the source folder.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()


def source_dir() -> Path:
    raw = os.environ.get("OPENCODE_SRC_DIR") or str(Path.home() / "v3" / "opencode-src")
    src = Path(raw).expanduser()
    if not src.is_dir():
        pytest.skip(f"opencode source folder is missing: {src}")
    if not (src / ".git").exists():
        pytest.skip(f"opencode source folder is not a git checkout: {src}")
    r = subprocess.run(["git", "-C", str(src), "cat-file", "-t", PIN],
                       capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != "commit":
        pytest.skip(f"pin {PIN} is absent from opencode source folder: {src}")
    return src


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r


def make_tree(dst: Path, pin: str, patches: Iterable[Path | str] = ()) -> Path:
    src = source_dir()
    _git("clone", "--shared", "--no-checkout", "--quiet", str(src), str(dst))
    _git("-C", str(dst), "checkout", "--quiet", "--detach", pin)
    for patch in patches:
        _git("-C", str(dst), "apply", str(patch))
    return dst


def remove_tree(dst: Path) -> None:
    shutil.rmtree(dst)


def passed_test_names(junit_file: Path) -> list[str]:
    """The names of the tests that passed, from a bun junit report: the console shows them only on some machines (it
    hides passing tests when some variables of its environment are set), and the report is the same everywhere."""
    import xml.etree.ElementTree as ET

    tree = ET.parse(junit_file)
    return [case.get("name", "") for case in tree.iter("testcase")
            if case.find("failure") is None and case.find("error") is None and case.find("skipped") is None]


#: What a bun test run may inherit from the environment of its parent: these names, the names that start with one of
#: the prefixes below, and what the suite itself adds. Nothing else is passed on: bun leaves passing tests out of its
#: console text when some variables of its environment are set, and the run needs them shown.
ENVIRONMENT_ALLOWED = ("PATH", "HOME", "TMPDIR", "LANG", "LANGUAGE", "TZ", "USER", "LOGNAME", "TERM", "SHELL")
ENVIRONMENT_PREFIXES = ("BUN", "LC_", "XDG_")


def bun_environment(extra: dict | None = None) -> dict:
    """The environment of a bun test run, built from an allow list: the names above, the BUN variables, and `extra`
    (the suite's own variables). No other variable of the parent reaches the run."""
    env = {name: value for name, value in os.environ.items()
           if name in ENVIRONMENT_ALLOWED or name.startswith(ENVIRONMENT_PREFIXES)}
    env.update(extra or {})
    return env


def bun_running_test(output: str, argv: list[str], cwd: Path | None = None) -> str:
    """What a bun run was doing when it was ended, from bun's own output only.

    Bun prints a (pass), (fail) or (skip) line as each test ends, so the test that was running is the one after the last
    of those lines: "the test after <that name> (<file>)", or "the first test of <file>" when none had ended. The
    source of the suite is not read, and no name is given that bun did not print."""
    import re

    ended = re.findall(r"^\((?:pass|fail|skip|todo)\) (.+?)(?: \[[0-9.]+m?s\])?$", output, re.M)
    files = ", ".join(Path(a).name for a in argv if re.search(r"\.test\.tsx?$", a)) or "the run"
    if ended:
        return f"the test after {ended[-1].strip()} ({files})"
    return f"the first test of {files}"
