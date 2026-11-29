"""A turn runs only on the model that the settings name.

The chat program must never send a turn to another model or provider when the
named model cannot be used. An unknown name ends the turn with one plain line
naming it, and no request leaves for any model host. A known model without a
key reaches only its own provider, and the person sees a plain line, never the
provider's text. Free models stay off without any setting. The title uses the
turn's own model. Every check runs the real built program with loopback
stand-ins only.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import settings as S  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "24-erpclaw-no-fallback.patch"
README = PATCHES / "README.md"
BUILD = REPO / "chatside" / "build.sh"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

# The one plain line for a named model that cannot be used, with the
# provider and model filled in (the core names them from the settings).
def _plain(provider: str, model: str) -> str:
    return (
        f"The model in your settings, {provider}/{model}, cannot be used. "
        "Check its name, its provider and its key."
    )


def _resolve_chat_binary() -> str:
    path = os.environ.get("ERPCLAW_CHAT_PATH")
    if not path:
        pytest.skip("ERPCLAW_CHAT_PATH is not set: the live checks need the built chat program")
    if not Path(path).is_file():
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {path}")
    return path


def _resolve_source_dir():
    raw = os.environ.get("OPENCODE_SRC_DIR") or str(Path.home() / "v3" / "opencode-src")
    src = Path(raw).expanduser()
    if not src.is_dir():
        pytest.skip(f"opencode source folder is missing: {src}")
    if not (src / ".git").exists():
        pytest.skip(f"opencode source folder is not a git checkout: {src}")
    r = subprocess.run(
        ["git", "-C", str(src), "cat-file", "-t", PIN],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0 or r.stdout.strip() != "commit":
        pytest.skip(f"pin {PIN} is absent from opencode source folder: {src}")
    return src


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(map(str, argv))} failed: {r.stderr.strip()[-2000:]}"
    return r


class _Recorder(ThreadingHTTPServer):
    """A loopback model host: records every request, answers as told."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *, status: int = 404, body: bytes = b""):
        self.requests: list[dict] = []
        self._status = status
        self._body = body
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length else b""
                try:
                    data = json.loads(raw.decode("utf-8") if raw else "{}")
                except (UnicodeDecodeError, ValueError):
                    data = {}
                with outer._lock:
                    outer.requests.append(
                        {"path": self.path, "body": data if isinstance(data, dict) else {}}
                    )
                self.send_response(outer._status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(outer._body)))
                self.end_headers()
                if outer._body:
                    self.wfile.write(outer._body)

            do_GET = do_POST = _answer

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def count(self) -> int:
        with self._lock:
            return len(self.requests)

    def models(self) -> list:
        with self._lock:
            return [entry["body"].get("model") for entry in self.requests]


@pytest.fixture
def _clean_flag(monkeypatch):
    """Run with the free-models flag unset, so only the program sets it."""
    monkeypatch.delenv("OPENCODE_DISABLE_FREE_MODELS", raising=False)
    return None


def _settings(
    *,
    books_base: str,
    model: str,
    providers: dict,
    title_on: bool = True,
) -> dict:
    """Settings with loopback providers only, no list limit."""
    agents: dict = {
        "erpclaw": {
            "mode": "primary",
            "description": "Test accounts assistant",
            "system": "You are a test assistant. Answer briefly.",
            "model": model,
            "steps": 20,
            "permissions": [{"action": "books_*", "resource": "*", "effect": "allow"}],
        }
    }
    if not title_on:
        agents["title"] = {"disabled": True}
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": model,
        "default_agent": "erpclaw",
        "share": "disabled",
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        "agents": agents,
        "mcp": {
            "servers": {
                "books": {
                    "type": "remote",
                    "url": f"{books_base.rstrip('/')}/mcp",
                    "headers": {"Authorization": "Bearer {env:ERPCLAW_BOOKS_TOKEN}"},
                    "oauth": False,
                    "codemode": False,
                    "protocol": "legacy",
                    "timeout": {"startup": 30000, "catalog": 30000, "execution": 660000},
                }
            }
        },
        "providers": providers,
        "plugins": ["-opencode.browser"],
        "compaction": {"auto": False},
        "warming": False,
    }


def _basic(password: str) -> str:
    return "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()


def _http(base: str, password: str, method: str, path: str, body=None, timeout: float = 30):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    headers["Authorization"] = _basic(password)
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _idle_error(chat, sid: str):
    """The last idle marker's error of a session, or None."""
    raw = chat.raw_messages(sid)
    for message in reversed(raw):
        if isinstance(message, dict) and message.get("type") == "idle":
            return message.get("error")
    return None


def _session_title(chat, sid: str):
    status, raw = _http(chat._base_url, chat._password, "GET", f"/api/session/{sid}")
    assert status == 200, raw[:300]
    data = json.loads(raw)
    info = data.get("data") if isinstance(data, dict) else None
    return info.get("title") if isinstance(info, dict) else None


def _trial_env(trial_dir: Path, token: str) -> tuple[dict, Path]:
    """A work folder with the trial environment of a run."""
    trial = str(trial_dir)
    env = S.trial_env(trial, keep_keys=())
    work = Path(trial) / "work"
    work.mkdir(parents=True, exist_ok=True)
    env["ERPCLAW_BOOKS_TOKEN"] = token
    env["ERPCLAW_TODAY"] = "2026-11-22"
    env["TZ"] = "UTC"
    env["PWD"] = str(work)
    env.pop("OPENCODE_DISABLE_FREE_MODELS", None)
    env.pop("OPENCODE_API_KEY", None)
    return env, work


def _write_settings(work: Path, settings: dict) -> None:
    (work / "opencode.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. An unknown model sends nothing, in `run` and in `serve`
# ---------------------------------------------------------------------------

UNKNOWN_PROVIDER = "ollama-cloud"
UNKNOWN_MODEL = "no-such-model"
UNKNOWN_REF = f"{UNKNOWN_PROVIDER}/{UNKNOWN_MODEL}"


def _unknown_providers(rec_a: _Recorder, rec_b: _Recorder) -> dict:
    return {
        UNKNOWN_PROVIDER: {"settings": {"baseURL": rec_a.url + "/v1"}},
        "openrouter": {"settings": {"baseURL": rec_b.url + "/v1"}},
    }


def test_live_unknown_model_through_serve_sends_nothing_and_shows_the_plain_line(
    tmp_path, _clean_flag
):
    """Serve with a session that names no model: both recorders get 0, and the
    turn ends with the one plain line naming the unknown model."""
    from tests.support import chatdrive

    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    rec_a = _Recorder()
    rec_b = _Recorder()
    try:
        cfg = _settings(
            books_base=books_base,
            model=UNKNOWN_REF,
            providers=_unknown_providers(rec_a, rec_b),
            title_on=True,
        )
        token = "t497-made-up-books-token-" + secrets.token_hex(8)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_base,
            books_token=token,
            books_today="2026-11-22",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        try:
            location = {"directory": chat._work_dir}
            status, raw = _http(
                chat._base_url,
                chat._password,
                "POST",
                "/api/session",
                {"agent": "erpclaw", "location": location},
            )
            assert status == 200, raw[:300]
            sid = json.loads(raw)["data"]["id"]
            status, raw = _http(
                chat._base_url, chat._password, "POST", f"/api/session/{sid}/prompt",
                {"text": "Who owes me money?"},
            )
            assert status == 200, raw[:300]
            assert chat.wait_idle(sid, 90)
            error = _idle_error(chat, sid)
            assert isinstance(error, dict), chat.raw_messages(sid)[-3:]
            assert error.get("type") == "provider.unavailable", error
            assert error.get("message") == _plain(UNKNOWN_PROVIDER, UNKNOWN_MODEL), error
            assert rec_a.count() == 0, rec_a.requests
            assert rec_b.count() == 0, rec_b.requests
        finally:
            chat.stop()
    finally:
        rec_a.shutdown()
        rec_a.server_close()
        rec_b.shutdown()
        rec_b.server_close()


def test_live_unknown_model_through_run_sends_nothing_and_shows_the_plain_line(
    tmp_path, _clean_flag
):
    """One question through `run`: both recorders get 0, and the output holds
    the one plain line naming the unknown model."""
    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    rec_a = _Recorder()
    rec_b = _Recorder()
    try:
        cfg = _settings(
            books_base=books_base,
            model=UNKNOWN_REF,
            providers=_unknown_providers(rec_a, rec_b),
            title_on=True,
        )
        token = "t497-made-up-books-token-" + secrets.token_hex(8)
        env, work = _trial_env(tmp_path / "trial", token)
        _write_settings(work, cfg)
        proc = subprocess.run(
            [chat_path, "run", "--standalone", "Who owes me money?"],
            env=env,
            cwd=str(work),
            capture_output=True,
            text=True,
            timeout=180,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert rec_a.count() == 0, rec_a.requests
        assert rec_b.count() == 0, rec_b.requests
        assert _plain(UNKNOWN_PROVIDER, UNKNOWN_MODEL) in out, out[-3000:]
    finally:
        rec_a.shutdown()
        rec_a.server_close()
        rec_b.shutdown()
        rec_b.server_close()


# ---------------------------------------------------------------------------
# 2. A known model without a key reaches only its own provider
# ---------------------------------------------------------------------------

AUTH_MARKER = "made-up-auth-marker-for-test-only"
KNOWN_REF = "anthropic/claude-haiku-5-5"


def test_live_known_model_without_a_key_reaches_only_its_own_provider(
    tmp_path, _clean_flag
):
    """The turn's requests reach only the named provider's recorder; the other
    recorder gets 0. The failure is a provider error, so the page shows its
    plain line instead of the provider's text."""
    from tests.support import chatdrive

    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    auth_body = json.dumps(
        {"type": "error", "error": {"type": "authentication_error", "message": AUTH_MARKER}}
    ).encode()
    rec_a = _Recorder(status=401, body=auth_body)
    rec_b = _Recorder()
    try:
        cfg = _settings(
            books_base=books_base,
            model=KNOWN_REF,
            providers={
                "anthropic": {"settings": {"baseURL": rec_a.url + "/v1"}},
                "openrouter": {"settings": {"baseURL": rec_b.url + "/v1"}},
            },
            title_on=True,
        )
        token = "t497-made-up-books-token-" + secrets.token_hex(8)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_base,
            books_token=token,
            books_today="2026-11-22",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        try:
            location = {"directory": chat._work_dir}
            status, raw = _http(
                chat._base_url,
                chat._password,
                "POST",
                "/api/session",
                {"agent": "erpclaw", "location": location},
            )
            assert status == 200, raw[:300]
            sid = json.loads(raw)["data"]["id"]
            status, raw = _http(
                chat._base_url, chat._password, "POST", f"/api/session/{sid}/prompt",
                {"text": "Who owes me money?"},
            )
            assert status == 200, raw[:300]
            assert chat.wait_idle(sid, 120)
            assert rec_a.count() >= 1, "the named provider saw no request"
            assert rec_b.count() == 0, rec_b.requests
            error = _idle_error(chat, sid)
            assert isinstance(error, dict), chat.raw_messages(sid)[-3:]
            assert str(error.get("type", "")).startswith("provider."), error
            assert AUTH_MARKER in str(error.get("message", "")), error
        finally:
            chat.stop()
    finally:
        rec_a.shutdown()
        rec_a.server_close()
        rec_b.shutdown()
        rec_b.server_close()


# ---------------------------------------------------------------------------
# 3. Free models stay off without any setting
# ---------------------------------------------------------------------------

FREE_CHECK_REF = "alpha/known-model"


def _alpha_providers(rec: _Recorder) -> dict:
    return {
        "alpha": {
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": rec.url + "/v1"},
            "models": {"known-model": {}},
        }
    }


def _provider_ids(data) -> list[str]:
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        items = data["data"]
    elif isinstance(data, list):
        items = data
    else:
        return []
    out = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            out.append(item["id"])
    return out


def _model_refs(data) -> list[str]:
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        items = data["data"]
    elif isinstance(data, list):
        items = data
    else:
        return []
    out = []
    for item in items:
        if isinstance(item, dict):
            provider = item.get("providerID")
            ident = item.get("id")
            if isinstance(provider, str) and isinstance(ident, str):
                out.append(f"{provider}/{ident}")
    return out


def test_live_serve_lists_no_free_provider_without_any_setting(tmp_path, _clean_flag):
    """With the flag unset, the served providers and models hold no built-in
    free provider."""
    from tests.support import chatdrive

    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    rec = _Recorder()
    try:
        cfg = _settings(
            books_base=books_base,
            model=FREE_CHECK_REF,
            providers=_alpha_providers(rec),
            title_on=True,
        )
        token = "t497-made-up-books-token-" + secrets.token_hex(8)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_base,
            books_token=token,
            books_today="2026-11-22",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        try:
            status, raw = _http(chat._base_url, chat._password, "GET", "/api/provider")
            assert status == 200, raw[:300]
            providers = _provider_ids(json.loads(raw))
            assert providers, raw[:500]
            assert "opencode" not in providers, providers
            assert "alpha" in providers, providers
            status, raw = _http(chat._base_url, chat._password, "GET", "/api/model")
            assert status == 200, raw[:300]
            refs = _model_refs(json.loads(raw))
            assert refs, raw[:500]
            assert [ref for ref in refs if ref.startswith("opencode/")] == [], refs
            assert FREE_CHECK_REF in refs, refs
            assert rec.count() == 0, rec.requests
        finally:
            chat.stop()
    finally:
        rec.shutdown()
        rec.server_close()


def test_live_command_lists_no_free_provider_without_any_setting(tmp_path, _clean_flag):
    """The `models` command, which starts the same way `run` does, lists no
    built-in free provider when the flag is unset."""
    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    rec = _Recorder()
    try:
        cfg = _settings(
            books_base=books_base,
            model=FREE_CHECK_REF,
            providers=_alpha_providers(rec),
            title_on=True,
        )
        token = "t497-made-up-books-token-" + secrets.token_hex(8)
        env, work = _trial_env(tmp_path / "trial", token)
        _write_settings(work, cfg)
        proc = subprocess.run(
            [chat_path, "models", "--standalone"],
            env=env,
            cwd=str(work),
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert proc.returncode == 0, (proc.returncode, (proc.stderr or "")[-2000:])
        lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
        assert lines, proc.stdout
        assert [line for line in lines if line.startswith("opencode/")] == [], lines
        assert FREE_CHECK_REF in lines, lines
        assert rec.count() == 0, rec.requests
    finally:
        rec.shutdown()
        rec.server_close()


# ---------------------------------------------------------------------------
# 4. The title uses the turn's own model
# ---------------------------------------------------------------------------

TITLE_PRIMARY = "primary-model"
TITLE_SMALL = "small-model"
TITLE_REF = f"alpha/{TITLE_PRIMARY}"
TITLE_TEXT = "A short title for the test"
TURN_TEXT = "Turn answer without any tool call."


def _is_title_request(body: dict) -> bool:
    """Whether an OpenAI chat request is the title agent's, by its framing."""
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        texts = []
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    texts.append(block["text"])
        for text in texts:
            if "Reply with only the title." in text:
                return True
    return False


class _TitleMock(ThreadingHTTPServer):
    """Loopback OpenAI host: turn gets one text, title gets another, by content."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - the base class's name
                if urllib.parse.urlparse(self.path).path != "/v1/chat/completions":
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8") if raw else "{}")
                except (UnicodeDecodeError, ValueError):
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                with outer._lock:
                    outer.requests.append(body)
                model = body.get("model", TITLE_PRIMARY)
                text = TITLE_TEXT if _is_title_request(body) else TURN_TEXT
                base = {"id": "mock-1", "object": "chat.completion.chunk",
                        "created": 0, "model": model}
                chunk1 = dict(base, choices=[{"index": 0, "delta": {
                    "role": "assistant", "content": text}, "finish_reason": None}])
                chunk2 = dict(base, choices=[{"index": 0, "delta": {},
                                              "finish_reason": "stop"}])
                chunk3 = dict(base, choices=[],
                              usage={"prompt_tokens": 0, "completion_tokens": 0,
                                     "total_tokens": 0})
                payload = (
                    f"data: {json.dumps(chunk1)}\n\n"
                    f"data: {json.dumps(chunk2)}\n\n"
                    f"data: {json.dumps(chunk3)}\n\n"
                    "data: [DONE]\n\n"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802 - the base class's name
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


def test_live_title_request_names_only_the_turn_model(tmp_path, _clean_flag):
    """One normal turn with the title on: every model request, the title one
    included, names exactly the settings' model id, and a title is set."""
    from tests.support import chatdrive

    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    mock = _TitleMock()
    try:
        cfg = _settings(
            books_base=books_base,
            model=TITLE_REF,
            providers={
                "alpha": {
                    "package": "@opencode/ai/providers/openai-compatible",
                    "settings": {"baseURL": mock.url.rstrip("/") + "/v1"},
                    "models": {
                        TITLE_PRIMARY: {},
                        TITLE_SMALL: {"family": "claude-haiku"},
                    },
                }
            },
            title_on=True,
        )
        token = "t497-made-up-books-token-" + secrets.token_hex(8)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_base,
            books_token=token,
            books_today="2026-11-22",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        try:
            location = {"directory": chat._work_dir}
            status, raw = _http(
                chat._base_url,
                chat._password,
                "POST",
                "/api/session",
                {"agent": "erpclaw", "location": location},
            )
            assert status == 200, raw[:300]
            sid = json.loads(raw)["data"]["id"]
            first = _session_title(chat, sid)
            assert first is None or first.startswith("New session"), first
            status, raw = _http(
                chat._base_url, chat._password, "POST", f"/api/session/{sid}/prompt",
                {"text": "Who owes me money?"},
            )
            assert status == 200, raw[:300]
            assert chat.wait_idle(sid, 120)
            title = None
            deadline = time.time() + 60
            while time.time() < deadline:
                title = _session_title(chat, sid)
                if title and not title.startswith("New session"):
                    break
                time.sleep(0.5)
            with mock._lock:
                seen = [body.get("model") for body in mock.requests]
                calls = list(mock.requests)
            assert title == TITLE_TEXT, (title, calls)
            assert len(seen) >= 2, seen
            assert set(seen) == {TITLE_PRIMARY}, seen
        finally:
            chat.stop()
    finally:
        mock.shutdown()
        mock.server_close()


# ---------------------------------------------------------------------------
# 6. The patch applies after the others, and the program builds
# ---------------------------------------------------------------------------


def test_patch_exists_and_readme_names_it():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "24-erpclaw-no-fallback.patch"
    assert PATCH.name in README.read_text(encoding="utf-8")


def test_build_check_ok():
    r = subprocess.run(
        ["bash", str(BUILD), "--check"], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr


def test_patch_applies_after_the_other_patches(tmp_path):
    src = _resolve_source_dir()
    dst = tmp_path / "src"
    shutil.copytree(
        src, dst, ignore=shutil.ignore_patterns("node_modules"), ignore_dangling_symlinks=True
    )
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])


def test_live_built_program_runs(tmp_path):
    """The built program starts: its `upgrade` fails at once with our line."""
    chat_path = _resolve_chat_binary()
    env = S.trial_env(str(tmp_path / "trial"), keep_keys=())
    env.pop("OPENCODE_DISABLE_FREE_MODELS", None)
    proc = subprocess.run(
        [chat_path, "upgrade"],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert "ERPClaw never updates itself" in out, out[-1500:]
