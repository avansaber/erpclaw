import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

REPO = Path(__file__).resolve().parents[2]
PATCH = REPO / "chatside" / "patches" / "02-erpclaw-name.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

EXPECTED_FILES = [
    "packages/cli/src/commands/commands.ts",
    "packages/tui/src/app.tsx",
    "packages/tui/src/attention.ts",
    "packages/tui/src/mini/runtime.lifecycle.ts",
    "packages/cli/src/acp/service.ts",
    "packages/cli/script/build.ts",
]

VISIBLE_FILES = [f for f in EXPECTED_FILES if f != "packages/cli/script/build.ts"]

NEW_LINES = [
    ("packages/cli/src/commands/commands.ts", 50, '  description: "ERPClaw command line interface",'),
    ("packages/tui/src/app.tsx", 643, '      setTerminalTitle(renderer, "ERPClaw")'),
    ("packages/tui/src/app.tsx", 650, '        setTerminalTitle(renderer, "ERPClaw")'),
    ("packages/tui/src/attention.ts", 35, 'const DEFAULT_TITLE = "ERPClaw"'),
    (
        "packages/tui/src/mini/runtime.lifecycle.ts",
        180,
        '    if (!title || isFallbackTitle(title)) return setTerminalTitle(renderer, "ERPClaw")',
    ),
    ("packages/cli/src/acp/service.ts", 144, '        agentInfo: { name: "ERPClaw", version: OPENCODE_VERSION },'),
    ("packages/cli/script/build.ts", 210, '      OPENCODE_CLI_NAME: "\'erpclaw\'",'),
]

KEEP_LINE = "Directory to start OpenCode in"


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def test_patch_stat_lists_six_files_with_seven_changed_lines():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name.endswith(".patch")
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    paths = set()
    for line in r.stdout.splitlines():
        if "|" not in line or "changed" in line:
            continue
        paths.add(line.split("|")[0].strip())
    assert paths == set(EXPECTED_FILES), r.stdout
    m = re.search(r"(\d+) files? changed,\s*(\d+) insertions?\(\+\),\s*(\d+) deletions?\(-\)", r.stdout)
    assert m, r.stdout
    assert (m.group(1), m.group(2), m.group(3)) == ("6", "7", "7"), r.stdout


def _resolve_source_dir():
    raw = os.environ.get("OPENCODE_SRC_DIR") or str(Path.home() / "v3" / "opencode-src")
    src = Path(raw).expanduser()
    if not src.is_dir():
        pytest.skip(f"opencode source folder is missing: {src}")
    if not (src / ".git").exists():
        pytest.skip(f"opencode source folder is not a git checkout: {src}")
    r = subprocess.run(["git", "-C", str(src), "cat-file", "-t", PIN], capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != "commit":
        pytest.skip(f"pin {PIN} is absent from opencode source folder: {src}")
    return src


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-name") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"), ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard"])
    _run(["git", "-C", str(dst), "checkout", "--detach", PIN])
    _run(["git", "-C", str(dst), "apply", str(PATCH)])
    return dst


def test_patch_applies_and_renames_seven_lines(patched_tree):
    for rel, lineno, expected in NEW_LINES:
        text = (patched_tree / rel).read_text(encoding="utf-8")
        lines = text.split("\n")
        assert len(lines) >= lineno, f"{rel} has fewer than {lineno} lines"
        assert lines[lineno - 1].lstrip(" ") == expected.lstrip(" "), f"{rel}:{lineno}"
    commands = (patched_tree / "packages/cli/src/commands/commands.ts").read_text(encoding="utf-8")
    assert KEEP_LINE in commands


def test_patched_tree_name_counts(patched_tree):
    total = 0
    for rel in VISIBLE_FILES:
        total += (patched_tree / rel).read_text(encoding="utf-8").count("ERPClaw")
    assert total == 6
    build = (patched_tree / "packages/cli/script/build.ts").read_text(encoding="utf-8")
    assert build.count("'erpclaw'") == 1
