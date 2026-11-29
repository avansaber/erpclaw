"""Our chat program never updates itself.

The build checks out a detached commit, so the channel becomes "detached",
not "local". Only a local build or OPENCODE_DISABLE_AUTOUPDATE skips the
update check, and no setting sets an update policy, so the default "notify"
applies. At each start the program would call opencode.ai for updates, and
"erpclaw upgrade" would install upstream opencode without our patches. The
model catalog is fetched from models.opencode.ai; tests switch it off, but
the customer setup does not.

The fix: the program never updates or replaces itself (update check off and
upgrade command off, by setting where opencode has one, else by our patch),
and it uses the pinned model list (no fetch, for customers too). An update
of ERPClaw comes only from our own build.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S

REPO = Path(__file__).resolve().parents[2]
PATCH = REPO / "chatside" / "patches" / "03-erpclaw-no-self-update.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
BUILD = REPO / "chatside" / "build.sh"
INSTALL = REPO / "chatside" / "INSTALL.md"

UPDATER = "packages/cli/src/services/updater.ts"
SERVER_PROCESS = "packages/cli/src/server-process.ts"
UPGRADE_HANDLER = "packages/cli/src/commands/handlers/upgrade.ts"

UPDATE_API = "https://opencode.ai/update/api/"
INSTALLER = "https://opencode.ai/v2/install"
MODELS_HOST = "models.opencode.ai"
NEVER_UPDATES = "ERPClaw never updates itself"
OWN_BUILD = "our own build"


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def test_trial_env_disables_autoupdate_and_models_fetch(tmp_path):
    env = S.trial_env(str(tmp_path / "trial"))
    models_fetch = env.get("OPENCODE_DISABLE_MODELS_FETCH")
    assert models_fetch == "1", "trial_env sets no OPENCODE_DISABLE_MODELS_FETCH"
    autoupdate = env.get("OPENCODE_DISABLE_AUTOUPDATE")
    assert autoupdate == "1", "trial_env sets no OPENCODE_DISABLE_AUTOUPDATE"


def test_build_sets_local_channel():
    text = BUILD.read_text(encoding="utf-8")
    assert "OPENCODE_CHANNEL" in text, "build.sh sets no OPENCODE_CHANNEL"
    assert "local" in text, "build.sh sets no local channel"


def test_patch_exists_and_names_updater_models_upgrade():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name.endswith(".patch")
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    assert UPDATER in r.stdout, r.stdout
    assert SERVER_PROCESS in r.stdout, r.stdout
    assert UPGRADE_HANDLER in r.stdout, r.stdout


def test_install_mentions_no_self_update():
    text = INSTALL.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "never updates" in lowered, "INSTALL.md says nothing about updates"
    assert OWN_BUILD in lowered, "INSTALL.md names no own build"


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
    dst = tmp_path_factory.mktemp("opencode-noupdate-clean") / "src"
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
    dst = tmp_path_factory.mktemp("opencode-noupdate-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"), ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    if PATCH.is_file():
        _run(["git", "-C", str(dst), "apply", str(PATCH)])
    return dst


def test_pin_shows_update_check_and_model_fetch(clean_tree):
    clean = clean_tree
    updater = (clean / UPDATER).read_text(encoding="utf-8")
    assert UPDATE_API in updater, "pin has no update check call"
    assert INSTALLER in updater, "pin has no upstream installer"
    assert '?? "notify"' in updater, "pin default policy is not notify"
    assert "OPENCODE_DISABLE_AUTOUPDATE" in updater
    server_process = (clean / SERVER_PROCESS).read_text(encoding="utf-8")
    assert "OPENCODE_DISABLE_MODELS_FETCH" in server_process
    assert "fetch: !truthy(process.env.OPENCODE_DISABLE_MODELS_FETCH)" in server_process
    upgrade = (clean / UPGRADE_HANDLER).read_text(encoding="utf-8")
    assert "updater.latest" in upgrade or "updater.upgrade" in upgrade


def test_patched_source_never_updates_and_uses_pinned_list(patched_tree):
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    patched = patched_tree
    updater = (patched / UPDATER).read_text(encoding="utf-8")
    assert NEVER_UPDATES in updater
    assert OWN_BUILD in updater
    assert '?? "disable"' in updater, "patched default policy is not disable"
    server_process = (patched / SERVER_PROCESS).read_text(encoding="utf-8")
    assert "fetch: false" in server_process, "patched server still fetches models"
    assert "pinned model list" in server_process.lower()
    upgrade = (patched / UPGRADE_HANDLER).read_text(encoding="utf-8")
    assert NEVER_UPDATES in upgrade
    assert OWN_BUILD in upgrade
