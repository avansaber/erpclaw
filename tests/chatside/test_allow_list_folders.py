"""A body field that names a folder must name the server's own folder.

The chat server answers only an allow list of routes. On an allowed route
the folder check compares the query, the header and a body ``location``
against the server's own folder. A body field named ``directory`` or
``cwd`` at any depth must do the same: it names the folder, so it must
name the server's own folder, compared as real paths without a trailing
slash, or the request is refused with the ``folder`` check (403
``not_allowed``, one refusal line, no value of the request). The
``location`` field keeps its shape (an object with ``directory`` only)
and its own-folder rule. The recorded-flow token scan also plants a
made-up model key beside the books token and scans every answer, the
event stream and the settings answers for it.

Live checks need ``ERPCLAW_CHAT_PATH`` (the built program) and skip
without it. The bun check runs on a copy of the pinned source with
every patch applied in name order and skips without the source folder.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_allow_list import REFUSAL, _World, _resolve_bun, _run  # noqa: E402
from test_chatside_route_header import PIN, _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH_SUFFIX = "-allow-list-folders.patch"
BUN_TEST = "test/erpclaw-allow-list-folders.test.ts"
LINE_PREFIX = "erpclaw allow list: refused "
MOCK_MODEL = {"providerID": "mock", "id": "mock-small"}


def _folder_patch() -> Path:
    found = sorted(p for p in PATCHES.glob(f"*{PATCH_SUFFIX}") if p.is_file())
    assert len(found) == 1, f"want one *{PATCH_SUFFIX} patch, found {found}"
    assert found[0].name.startswith("27-"), found[0].name
    return found[0]


def _refusal_lines(world: _World) -> list[str]:
    return [line for line in world.chat._drain.text().splitlines()
            if line.startswith(LINE_PREFIX)]


def _wait_refusals(world: _World, count: int) -> list[str]:
    deadline = time.time() + 5
    while time.time() < deadline and len(_refusal_lines(world)) < count:
        time.sleep(0.05)
    time.sleep(0.3)
    return _refusal_lines(world)


@pytest.fixture
def world(tmp_path):
    w = _World(tmp_path)
    try:
        yield w
    finally:
        w.close()


def test_live_a_body_directory_outside_the_own_folder_is_refused(world, tmp_path):
    sid = world.session()
    foreign = str(tmp_path / "elsewhere")
    count = len(_refusal_lines(world))
    status, raw = world.call("POST", f"/api/session/{sid}/prompt",
                             {"text": "Hello.", "directory": foreign})
    assert (status, raw) == (403, REFUSAL), (status, raw[:300])
    new = _wait_refusals(world, count + 1)[count:]
    assert new == [f"{LINE_PREFIX}folder POST /api/session/:sessionID/prompt"], new
    assert foreign not in new[0] and world.work not in new[0]
    assert world.mock_server.requests == [], "a refused message reached the stand-in model"


def test_live_a_nested_cwd_outside_the_own_folder_is_refused(world, tmp_path):
    foreign = str(tmp_path / "elsewhere")
    count = len(_refusal_lines(world))
    body = {"agent": "erpclaw", "model": MOCK_MODEL,
            "location": {"directory": world.work},
            "metadata": {"cwd": foreign}}
    status, raw = world.call("POST", "/api/session", body)
    assert (status, raw) == (403, REFUSAL), (status, raw[:300])
    new = _wait_refusals(world, count + 1)[count:]
    assert new == [f"{LINE_PREFIX}folder POST /api/session"], new


def test_live_a_body_directory_naming_the_own_folder_passes(world):
    sid = world.session()
    count = len(_refusal_lines(world))
    for folder in (world.work, world.work + "/"):
        status, raw = world.call(
            "POST", "/api/session",
            {"agent": "erpclaw", "model": MOCK_MODEL, "directory": folder})
        assert status == 200, (folder, status, raw[:300])
        status, raw = world.call(
            "POST", "/api/session",
            {"agent": "erpclaw", "model": MOCK_MODEL,
             "location": {"directory": world.work},
             "metadata": {"cwd": folder}})
        assert status == 200, (folder, status, raw[:300])
    status, raw = world.call("POST", f"/api/session/{sid}/prompt",
                             {"text": "Hello.", "directory": world.work})
    assert status == 200, (status, raw[:300])
    status, raw = world.call("POST", f"/api/session/{sid}/prompt",
                             {"text": "Hello again.", "cwd": world.work + "/"})
    assert status == 200, (status, raw[:300])
    deadline = time.time() + 30
    while time.time() < deadline and len(world.mock_server.requests) < 2:
        time.sleep(0.25)
    assert len(world.mock_server.requests) >= 2, "an admitted message never reached the model"
    assert _refusal_lines(world)[count:] == [], _refusal_lines(world)[count:]


# ---------------------------------------------------------------------------
# bun, on a copy of the pinned source with every patch in name order
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    bun = _resolve_bun()
    dst = tmp_path_factory.mktemp("opencode-folders") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    for patch in sorted(PATCHES.glob("*.patch"), key=lambda p: p.name):
        _run(["git", "-C", str(dst), "apply", str(patch)])
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=dst, env=env,
                       capture_output=True, text=True, timeout=1200)
    assert r.returncode == 0, f"bun install failed: {r.stderr[-2000:]}"
    return dst, bun, env


def test_bun_fieldsRefuse_names_directory_and_cwd(patched_tree):
    _folder_patch()
    dst, bun, env = patched_tree
    assert (dst / "packages" / "server" / BUN_TEST).is_file(), BUN_TEST
    r = subprocess.run([bun, "test", BUN_TEST], cwd=dst / "packages" / "server",
                       env=env, capture_output=True, text=True, timeout=900)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, out[-4000:]
    assert re.search(r"\b[1-9][0-9]* pass\b", out), out[-3000:]
    assert re.search(r"\b0 fail\b", out), out[-3000:]


def test_live_the_model_key_is_in_no_answer_of_the_recorded_flow(tmp_path, monkeypatch):
    """The recorded flow with a planted made-up model key: the key is in
    no answer, no event and no settings answer of the flow."""
    import test_allow_list as allow

    allow.test_live_the_books_token_is_in_no_answer_of_the_recorded_flow(tmp_path, monkeypatch)
