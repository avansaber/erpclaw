"""The chat password setting is named OPENCODE_PASSWORD where a person reads it.

Step 8 of the README sets and exports OPENCODE_PASSWORD and no longer
sets the old name. The chat server refuses to start without a password
with words naming OPENCODE_PASSWORD, and it starts when only that name
is set. The program still honours the old name where it reads it, so a
set-up that sets only the old name still starts.

Static checks run on a copy of the pinned source with every patch
applied in name order. Live checks run the built chat program when
ERPCLAW_CHAT_PATH names it; without it, the applied copy is the proof
of the shipped error words.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import settings as S  # noqa: E402

from _opencode_tree import make_tree, remove_tree  # noqa: E402

README = REPO / "README.md"
PATCHES = REPO / "chatside" / "patches"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

NEW_NAME = "OPENCODE_PASSWORD"
OLD_NAME = "OPENCODE_SERVER_PASSWORD"
REFUSAL_NEW = "Refusing to start the chat server without a password: set OPENCODE_PASSWORD."
REFUSAL_OLD = "Refusing to start the chat server without a password: set OPENCODE_SERVER_PASSWORD."

SERVE_START_TIMEOUT = 90.0


def _made_up(*words: str) -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(words)


MADE_UP = _made_up("passwordname", "made", "up", "test", "only")
DUMMY_BOOKS = _made_up("dummy", "entry", "for", "passwordname", "test")


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(map(str, argv))} failed: {r.stderr.strip()}"
    return r


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _chat_binary() -> str | None:
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_file():
        return str(candidate)
    pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")


def _trial_env(trial_dir: str) -> tuple[dict, str]:
    env = S.trial_env(trial_dir)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(name, None)
    work = os.path.join(trial_dir, "work")
    cfg = S.render(books_url="http://127.0.0.1:9/", model="mock/mock-small",
                   mock_url="http://127.0.0.1:9/")
    with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    env["ERPCLAW_BOOKS_TOKEN"] = DUMMY_BOOKS
    env["ERPCLAW_TODAY"] = "2026-11-15"
    env["TZ"] = "UTC"
    return env, work


def _start_serve_with(chat_path: str, trial_dir: str, password_env: dict):
    """Start ``serve`` on a free port with exactly ``password_env`` set."""
    env, work = _trial_env(trial_dir)
    assert NEW_NAME not in env
    assert OLD_NAME not in env
    env.update(password_env)
    port = _free_port()
    proc = subprocess.Popen(
        [chat_path, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
        env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    deadline = time.monotonic() + SERVE_START_TIMEOUT
    tail = ""
    started = False
    while time.monotonic() < deadline and proc.poll() is None:
        line = proc.stdout.readline()
        if line:
            tail = (tail + line)[-2000:]
            if re.search(r"server listening on \S+", line):
                started = True
                break
    if not started:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        pytest.fail(f"serve did not start: {tail or 'no output'}")
    return proc


def _stop(proc) -> None:
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _refusal_output(chat_path: str, trial_dir: str) -> subprocess.CompletedProcess:
    env, work = _trial_env(trial_dir)
    assert NEW_NAME not in env
    assert OLD_NAME not in env
    return subprocess.run(
        [chat_path, "serve", "--hostname", "127.0.0.1", "--port", str(_free_port())],
        env=env, cwd=work, capture_output=True, text=True, timeout=180)


@pytest.fixture(scope="module")
def applied_tree(tmp_path_factory):
    """A copy of the pin with every patch applied in name order."""
    dst = tmp_path_factory.mktemp("opencode-password-name") / "src"
    make_tree(dst, PIN)
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert patches, "no patch files in chatside/patches"
    for one in patches:
        _run(["git", "-C", str(dst), "apply", "--check", str(one)])
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def test_readme_step_sets_the_new_name():
    """Step 8 sets and exports the new name, and no longer sets the old one."""
    text = README.read_text(encoding="utf-8")
    start = text.index("## 8. Run it")
    step = text[start:text.index("## 9.", start)]
    assert f"read -rs {NEW_NAME} && export {NEW_NAME}" in step, step
    assert OLD_NAME not in step, step


def test_serve_starts_with_only_the_new_name(applied_tree):
    """Only the new name set starts ``serve``; no password refuses naming it."""
    process = (applied_tree / "packages/cli/src/server-process.ts").read_text(
        encoding="utf-8")
    assert REFUSAL_NEW in process, "the start error does not name the new name"
    assert REFUSAL_OLD not in process, "the start error still names the old name"
    chat_path = _chat_binary()
    if chat_path is None:
        return
    proc = _start_serve_with(chat_path, str(applied_tree.parent / "trial-new"),
                             {NEW_NAME: MADE_UP})
    try:
        assert proc.poll() is None, "serve with only the new name set is not running"
    finally:
        _stop(proc)
    refused = _refusal_output(chat_path, str(applied_tree.parent / "trial-none"))
    combined = (refused.stdout or "") + (refused.stderr or "")
    assert refused.returncode != 0, "serve started without a password"
    assert NEW_NAME in combined, f"the refusal names no setting: {combined[-1500:]}"
    assert REFUSAL_OLD not in combined, f"the refusal names the old name: {combined[-1500:]}"
    assert MADE_UP not in combined, "the refusal prints a password value"


def test_serve_starts_with_only_the_old_name(applied_tree):
    """A set-up that sets only the old name still starts ``serve``."""
    env_ts = (applied_tree / "packages/cli/src/env.ts").read_text(encoding="utf-8")
    assert f'Config.Redacted("{NEW_NAME}")' in env_ts
    assert f'Config.Redacted("{OLD_NAME}")' in env_ts
    chat_path = _chat_binary()
    if chat_path is None:
        return
    proc = _start_serve_with(chat_path, str(applied_tree.parent / "trial-old"),
                             {OLD_NAME: MADE_UP})
    try:
        assert proc.poll() is None, "serve with only the old name set is not running"
    finally:
        _stop(proc)
