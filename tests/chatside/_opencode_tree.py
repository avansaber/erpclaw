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
