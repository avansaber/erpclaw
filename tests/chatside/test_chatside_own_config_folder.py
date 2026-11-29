"""The chat program uses its own configuration folder.

opencode roots its global paths (data, cache, config, state) under one
folder name, ``opencode`` (``packages/util/src/global.ts``: ``const app =
"opencode"``), so our chat program reads a customer's own global
``~/.config/opencode/opencode.json`` with every request. The fix: our build
renames that folder to ``erpclaw-chat`` by patch, in the one place where the
name lives, so no launcher or runner must set a variable.

On the main build this test fails: ``debug paths config`` names the
upstream folder. After the fix it passes.
"""

import os
import subprocess
import sys
import shutil
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import settings as S  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "05-erpclaw-only-our-instructions.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
Patches_README = REPO / "chatside" / "patches" / "README.md"

GLOBAL = "packages/util/src/global.ts"
OUR_FOLDER = "erpclaw-chat"
UPSTREAM_FOLDER = "opencode"


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def test_patch_exists_and_names_the_global_paths():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name.endswith(".patch")
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    assert GLOBAL in r.stdout, r.stdout


def test_patches_readme_names_the_new_patch():
    text = Patches_README.read_text(encoding="utf-8")
    assert "05-erpclaw-only-our-instructions.patch" in text, text
    lowered = text.lower()
    assert "config" in lowered, text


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
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-ownfolder-clean") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"), ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    return dst


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-ownfolder-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"), ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    if PATCH.is_file():
        _run(["git", "-C", str(dst), "apply", str(PATCH)])
    return dst


def test_pin_roots_the_global_paths_at_upstream_name(clean_tree):
    text = (clean_tree / GLOBAL).read_text(encoding="utf-8")
    assert 'const app = "opencode"' in text


def test_patched_source_roots_the_global_paths_at_our_name(patched_tree):
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    text = (patched_tree / GLOBAL).read_text(encoding="utf-8")
    assert f'const app = "{OUR_FOLDER}"' in text, "patched global paths are not ours"
    assert 'const app = "opencode"' not in text
    assert "ERPClaw" in text


def _resolve_chat_binary():
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


def test_config_folder_is_ours(tmp_path):
    """``debug paths`` names our own folder, never upstream's.

    Needs ERPCLAW_CHAT_PATH (the built chat program under test). On the
    main build this test fails: config is ``.../opencode``. After the fix
    it passes: config is ``.../erpclaw-chat``.
    """
    chat_path = _resolve_chat_binary()
    trial_dir = str(tmp_path / "trial")
    env = S.trial_env(trial_dir)
    work = os.path.join(trial_dir, "work")
    try:
        proc = subprocess.run(
            [chat_path, "debug", "paths", "config"],
            env=env,
            cwd=work,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("debug paths config never answered")
    except OSError as exc:
        pytest.fail(f"cannot run the program: {exc}")
    assert proc.returncode == 0, f"debug paths config failed: {(proc.stderr or '')[:300]}"
    got = (proc.stdout or "").strip()
    want = os.path.join(env["XDG_CONFIG_HOME"], OUR_FOLDER)
    assert got == want, f"config folder is {got!r}, want {want!r}"
    assert f"/{UPSTREAM_FOLDER}" not in got, f"config folder still names upstream: {got!r}"
