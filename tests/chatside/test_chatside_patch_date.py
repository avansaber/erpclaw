import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

REPO = Path(__file__).resolve().parents[2]
PATCH = REPO / "chatside" / "patches" / "01-erpclaw-date-env.patch"
TARGET = "packages/core/src/instructions/builtins.ts"

NEW_LINE = (
    "              read: process.env.ERPCLAW_TODAY "
    "? Effect.succeed(process.env.ERPCLAW_TODAY) "
    ": DateTime.nowAsDate.pipe(Effect.map((date) => date.toDateString())),"
)


def test_patch_exists_and_stat():
    assert PATCH.name.endswith(".patch")
    assert PATCH.is_file(), f"patch file missing: {PATCH}"
    text = PATCH.read_text(encoding="utf-8")
    headers = [line for line in text.splitlines() if line.startswith("diff --git ")]
    assert headers, "patch holds no diff header"
    assert TARGET in headers[0], headers[0]
    r = subprocess.run(
        ["git", "apply", "--stat", str(PATCH)],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert r.returncode == 0, r.stderr
    file_lines = [line for line in r.stdout.splitlines() if "|" in line]
    assert len(file_lines) == 1, r.stdout
    assert TARGET in file_lines[0], r.stdout
    assert "1 file changed" in r.stdout, r.stdout
    assert "1 insertion(+)" in r.stdout, r.stdout
    assert "22 deletions(-)" in r.stdout, r.stdout


def test_patch_holds_exact_new_line():
    text = PATCH.read_text(encoding="utf-8")
    added = [
        line
        for line in text.splitlines()
        if line.startswith("+") and not line.startswith("+++") and "ERPCLAW_TODAY" in line
    ]
    assert len(added) == 1, added
    assert added[0].count("ERPCLAW_TODAY") == 2, added[0]
    got = added[0][1:]
    assert got.lstrip(" ") == NEW_LINE.lstrip(" "), repr(got)


def test_patch_applies_on_clean_pin_checkout(tmp_path):
    src = Path(os.path.expanduser(os.environ.get("OPENCODE_SRC_DIR") or "~/v3/opencode-src"))
    if not src.is_dir():
        pytest.skip(f"opencode source folder missing: {src}")
    if not (src / ".git").exists():
        pytest.skip(f"opencode source folder is not a git checkout: {src}")
    pin_file = REPO / "chatside" / "PIN"
    pin = pin_file.read_text(encoding="utf-8").strip() if pin_file.is_file() else ""
    if not pin:
        pytest.skip(f"opencode pin file missing: {pin_file}")
    # Clone (copy) the shared source to a temp folder; the shared copy is never written to.
    dst = tmp_path / "opencode-src"
    r = subprocess.run(
        ["git", "clone", "--quiet", str(src), str(dst)],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    r = subprocess.run(
        ["git", "-C", str(dst), "cat-file", "-e", pin],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        pytest.skip(f"opencode pin {pin} absent in {src}")
    r = subprocess.run(
        ["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        pytest.skip(f"opencode pin {pin} absent in {src}")
    subprocess.run(
        ["git", "-C", str(dst), "reset", "--hard", "--quiet"],
        capture_output=True,
        text=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(dst), "clean", "-fdq"],
        capture_output=True,
        text=True,
        check=True,
    )
    r = subprocess.run(
        ["git", "-C", str(dst), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert r.stdout.strip() == "", r.stdout
    r = subprocess.run(
        ["git", "-C", str(dst), "apply", str(PATCH)],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    content = (dst / TARGET).read_text(encoding="utf-8")
    assert "ERPCLAW_TODAY" in content
    assert "core/date" in content
    assert "core/environment" not in content
    assert "<env>" not in content
