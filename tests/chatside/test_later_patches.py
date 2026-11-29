"""The patch 06 tests hold when later patches come, also patches that add a new file.

Patch 06's order check meant "last of the patches numbered 01 to 06", and the
``pinned_files`` fixture read every file the patches name at the pin, which
fails as soon as a later patch adds a file the pin does not have. These tests
copy ``chatside/patches/`` aside, add such a later patch, and run the module's
own order check and fixture steps against the copy, so the rule lives in one
place only.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

import test_chatside_chunk_provider as chunk  # noqa: E402

NEW_FILE = "packages/app/src/later-patch-probe.ts"
PATCH_07 = "07-later-new-file.patch"
TEETH_PATCH = "06-zzz-later-teeth.patch"


def _new_file_patch(path: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "index 0000000..d95f3ad\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        "@@ -0,0 +1 @@\n"
        "+// Probe: a later patch that adds a new file.\n"
    )


def _patches_with_extra(tmp_path: Path, name: str, text: str) -> Path:
    dst = tmp_path / "patches"
    shutil.copytree(chunk.PATCHES, dst)
    (dst / name).write_text(text, encoding="utf-8")
    return dst


def _pinned_files_fn():
    fn = getattr(chunk.pinned_files, "__wrapped__", None)
    if fn is None:  # pragma: no cover - older pytest wraps fixtures differently
        fn = chunk.pinned_files._get_wrapped_function()
    return fn


def test_order_check_passes_with_a_later_patch(tmp_path, monkeypatch):
    patches = _patches_with_extra(tmp_path, PATCH_07, _new_file_patch(NEW_FILE))
    names = sorted(p.name for p in patches.glob("*.patch"))
    assert PATCH_07 in names and PATCH_07 > chunk.PATCH.name
    monkeypatch.setattr(chunk, "PATCHES", patches)
    chunk.test_patch_06_comes_last_in_name_order()


def test_order_check_still_fails_for_a_second_06_patch(tmp_path, monkeypatch):
    patches = _patches_with_extra(tmp_path, TEETH_PATCH,
                                  _new_file_patch("packages/app/src/later-teeth-probe.ts"))
    assert TEETH_PATCH > chunk.PATCH.name
    monkeypatch.setattr(chunk, "PATCHES", patches)
    with pytest.raises(AssertionError):
        chunk.test_patch_06_comes_last_in_name_order()


def test_fixture_steps_pass_with_a_new_file_patch(tmp_path, tmp_path_factory, monkeypatch):
    src = chunk._resolve_source_dir()
    patches = _patches_with_extra(tmp_path, PATCH_07, _new_file_patch(NEW_FILE))
    files = sorted({name for patch in sorted(patches.glob("*.patch"), key=lambda p: p.name)
                    for name in chunk._patch_files(patch)})
    assert NEW_FILE in files
    # The new file is really absent at the pin, and reading everything there fails.
    assert subprocess.run(["git", "-C", str(src), "ls-tree", "-r", "--name-only",
                           chunk.PIN, "--", NEW_FILE],
                          capture_output=True, text=True, check=True).stdout == ""
    before = subprocess.run(["git", "-C", str(src), "archive", chunk.PIN, *files],
                            capture_output=True)
    assert before.returncode != 0
    monkeypatch.setattr(chunk, "PATCHES", patches)
    dst = _pinned_files_fn()(tmp_path_factory)
    assert not (dst / "pin" / NEW_FILE).exists()
    assert (dst / "patched" / NEW_FILE).is_file()


def test_fixture_steps_fail_when_a_patch_changes_a_file_missing_at_pin(
        tmp_path, tmp_path_factory, monkeypatch):
    name = "07-missing-file.patch"
    path = "packages/app/src/missing-file-probe.ts"
    text = (
        f"diff --git a/{path} b/{path}\n"
        "index 1111111..2222222 100644\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1 +1 @@\n"
        "-// before\n"
        "+// after: probe, a later patch that changes a missing file.\n"
    )
    patches = _patches_with_extra(tmp_path, name, text)
    names = sorted(p.name for p in patches.glob("*.patch"))
    assert name in names and name > chunk.PATCH.name
    # The changed file is really absent at the pin, so the apply step must fail.
    src = chunk._resolve_source_dir()
    assert subprocess.run(["git", "-C", str(src), "ls-tree", "-r", "--name-only",
                           chunk.PIN, "--", path],
                          capture_output=True, text=True, check=True).stdout == ""
    monkeypatch.setattr(chunk, "PATCHES", patches)
    with pytest.raises(AssertionError) as excinfo:
        _pinned_files_fn()(tmp_path_factory)
    assert name in str(excinfo.value)
