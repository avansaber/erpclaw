"""Check 2: the plugin loads with the core and its declared plugins only."""
from __future__ import annotations

import os
import subprocess
import sys

NUMBER = 2
TITLE = "The plugin loads with the core and its declared plugins only"


def run(target, engine) -> list[str]:
    """The target was loaded alone, and its fresh books open with those plugins only."""
    if target.load_error:
        return [target.load_error]
    if not target.loaded_alone:
        name = target.plugin.name if target.plugin is not None else "unknown"
        return [f"plugin {name} was not loaded alone"]
    from erpclaw_core.plugins import BooksRefused, check_books

    try:
        with engine.connect() as conn:
            check_books(conn)
    except BooksRefused as e:
        return [str(e)]
    return []


def in_subprocess(name: str, url: str) -> list[str]:
    """Check 2 for an installed plugin from a full process: the kit command in a fresh
    process, with the database in its environment. Returns its problems."""
    env = dict(os.environ)
    env["ERPCLAW_PG_TEST_URL"] = url
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "erpclaw_plugin_kit", "--plugin", name, "--only", "2"],
            env=env, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return [f"check 2 for {name} timed out"]
    if proc.returncode == 0:
        return []
    for line in proc.stdout.splitlines():
        _, sep, problem = line.partition(": failed: ")
        if sep:
            return [problem]
    err = proc.stderr.strip().splitlines()
    if err:
        return [err[0]]
    out = proc.stdout.strip().splitlines()
    return [out[0] if out else f"check 2 for {name} failed with exit {proc.returncode}"]
