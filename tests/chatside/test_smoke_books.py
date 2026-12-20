"""The build's smoke test has books that answer.

Patch 22 ends a session's first turn with the one plain line,
before the model, also when nothing listens at the books address. The
smoke test of the build (``chatside/smoke.py``) pointed its books at
``127.0.0.1:9``, so its first turn never reached the stand-in model and the
build failed. Now the smoke starts a stand-in books server (standard
library only, 127.0.0.1, a free port, one harmless tool, no writes) for its
serve check, and stops it in a ``finally``, also on a failure. One more
smoke check keeps the dead address: the books at ``127.0.0.1:9``, the plain
line shows and the stand-in model sees no request.

The stand-in's own checks need no build. The live check needs
``ERPCLAW_CHAT_PATH`` (the built program).
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import smoke as smoke_mod  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "22-erpclaw-books-ready.patch"
PATCH_41 = REPO / "chatside" / "patches" / "41-erpclaw-consent-check.patch"
UA_MARKER = "opencode/erpclaw/0.0.0-standin/cli"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _post(url: str, payload, accept: str = "application/json, text/event-stream"):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept": accept},
        method="POST",
    )
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read().decode()


def _get(url: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"Accept": "text/event-stream"}, method="GET")
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers


def _listens(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


class _Kept:
    """Records each stand-in books server that the smoke makes."""

    def __init__(self) -> None:
        self.made: list = []

    def install(self, monkeypatch) -> None:
        real = smoke_mod._Books
        kept = self

        class _Recorded(real):
            def __init__(self, addr) -> None:
                super().__init__(addr)
                kept.made.append(self)

        monkeypatch.setattr(smoke_mod, "_Books", _Recorded)


def _program(path: Path, body: str) -> Path:
    path.write_text(f"#!/bin/sh\n# User agent marker: {UA_MARKER}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------------
# The stand-in books server
# ---------------------------------------------------------------------------

@pytest.fixture()
def books():
    server = smoke_mod._Books(("127.0.0.1", 0))
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def test_the_stand_in_books_listen_on_loopback_only(books):
    host, port = books.server_address[:2]
    assert host == "127.0.0.1"
    assert port > 0


def test_the_stand_in_books_answer_the_handshake_and_list_one_harmless_tool(books):
    url = f"http://127.0.0.1:{books.server_address[1]}{smoke_mod.BOOKS_MCP_PATH}"
    status, headers, body = _post(url, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "0"}},
    })
    assert status == 200, body
    assert headers.get("Content-Type", "").startswith("application/json")
    answer = json.loads(body)
    assert answer["id"] == 1
    # The client's own version comes back, and the server offers tools only.
    assert answer["result"]["protocolVersion"] == "2025-03-26"
    assert answer["result"]["capabilities"] == {"tools": {}}
    assert "instructions" not in answer["result"]

    status, _, body = _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202 and body == ""

    status, _, body = _post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert status == 200, body
    tools = json.loads(body)["result"]["tools"]
    assert len(tools) == 1, tools
    tool = tools[0]
    assert tool["name"] == smoke_mod.BOOKS_TOOL["name"]
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["annotations"]["destructiveHint"] is False
    assert tool["inputSchema"] == {"type": "object", "properties": {}}

    status, _, body = _post(url, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": tool["name"], "arguments": {}}})
    assert status == 200, body
    result = json.loads(body)["result"]
    assert result == {"content": [{"type": "text", "text": smoke_mod.BOOKS_TOOL_TEXT}], "isError": False}

    status, _, body = _post(url, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                  "params": {"name": "post_invoice", "arguments": {}}})
    assert status == 200
    assert json.loads(body)["error"]["code"] == -32601

    status, _, body = _post(url, {"jsonrpc": "2.0", "id": 5, "method": "ping"})
    assert json.loads(body) == {"jsonrpc": "2.0", "id": 5, "result": {}}

    with books.lock:
        methods = list(books.methods)
    assert methods == ["initialize", "notifications/initialized", "tools/list",
                       "tools/call", "tools/call", "ping"], methods


def test_the_stand_in_books_answer_the_consent_check_live_and_do_not_list_it(books):
    # Patch 41 asks the books before every model request (``check_consent``,
    # never offered to the model). Books that need no consent answer live, so
    # the serve check's first request reaches the stand-in model.
    url = f"http://127.0.0.1:{books.server_address[1]}{smoke_mod.BOOKS_MCP_PATH}"
    status, _, body = _post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert status == 200, body
    names = [tool["name"] for tool in json.loads(body)["result"]["tools"]]
    assert smoke_mod.BOOKS_CONSENT_CHECK not in names, names

    status, _, body = _post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "check_consent", "arguments": {}}})
    assert status == 200, body
    result = json.loads(body)["result"]
    assert result["isError"] is False
    assert [part["type"] for part in result["content"]] == ["text"]
    assert json.loads(result["content"][0]["text"]) == {"kind": "consent", "consent": "live"}


def test_the_smoke_consent_check_matches_patch_41():
    text = PATCH_41.read_text(encoding="utf-8")
    assert f'export const CHECK_TOOL = "{smoke_mod.BOOKS_CONSENT_CHECK}"' in text
    assert 'answer.kind === "consent") return answer.consent === "live"' in text


def test_the_stand_in_books_refuse_the_event_stream_and_other_paths(books):
    base = f"http://127.0.0.1:{books.server_address[1]}"
    status, headers = _get(base + smoke_mod.BOOKS_MCP_PATH)
    # 405 is the protocol's "no event stream here", which the client accepts.
    assert status == 405
    assert headers.get("Allow") == "POST"
    status, _, _ = _post(base + "/other", {"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert status == 404
    status, _, body = _post(base + smoke_mod.BOOKS_MCP_PATH, "not an object")
    assert status == 202, body  # nothing in it asks for an answer
    with books.lock:
        assert books.methods == []


# ---------------------------------------------------------------------------
# The smoke's settings
# ---------------------------------------------------------------------------

def test_the_dead_address_check_keeps_port_9_and_patch_22_s_line():
    assert smoke_mod.BOOKS_DOWN_URL == "http://127.0.0.1:9/"
    found = re.findall(r'^\+export const BOOKS_NOT_READY_TEXT = "([^"]+)"$',
                       PATCH.read_text(encoding="utf-8"), flags=re.M)
    assert found == [smoke_mod.BOOKS_NOT_READY_TEXT], found


def test_the_serve_check_renders_the_stand_in_books_address():
    text = (REPO / "chatside" / "smoke.py").read_text(encoding="utf-8")
    main = text[text.index("def main("):]
    renders = re.findall(r"chat_settings\.render\(\s*books_url=([A-Za-z_\"./:0-9]+)", main)
    # The serve check's settings use the stand-in; only the books-down settings use port 9.
    assert renders == ["books_url", "BOOKS_DOWN_URL"], renders
    assert "127.0.0.1:9" not in main


def test_a_stand_in_program_skips_the_books_down_check_without_real_build(tmp_path):
    lines: list = []
    smoke_mod.check_books_down("/nonexistent", {}, None, str(tmp_path), None, lines.append, is_real=False)
    assert lines == ["books down: skipped (no debug paths)"]
    with pytest.raises(smoke_mod.SmokeFail, match="books-down"):
        smoke_mod.check_books_down("/nonexistent", {}, None, str(tmp_path), None, lines.append,
                                   is_real=False, real_build=True)


# ---------------------------------------------------------------------------
# The stand-in books stop when the smoke ends, also on a failure
# ---------------------------------------------------------------------------

def test_the_stand_in_books_stop_when_the_smoke_fails(tmp_path, monkeypatch, capsys):
    kept = _Kept()
    kept.install(monkeypatch)
    # A program whose upgrade passes: the smoke fails after the books started.
    prog = _program(tmp_path / "erpclaw-standin", "exit 0")
    code = smoke_mod.main([str(prog), "--work", str(tmp_path / "trial")])
    out = capsys.readouterr().out
    assert code == 1, out
    assert "smoke: FAIL: upgrade passed" in out, out
    assert len(kept.made) == 1
    books = kept.made[0]
    port = books.server_address[1]
    assert f"smoke: stand-in books: http://127.0.0.1:{port}/" in out
    assert books.socket.fileno() == -1, "the stand-in books' socket is still open"
    assert not _listens(port), "the stand-in books still listen after the smoke failed"


# ---------------------------------------------------------------------------
# Live: the smoke on the built program
# ---------------------------------------------------------------------------

def _resolve_chat_binary() -> str:
    path = os.environ.get("ERPCLAW_CHAT_PATH")
    if not path:
        pytest.skip("ERPCLAW_CHAT_PATH is not set: the live checks need the built chat program")
    if not Path(path).is_file():
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {path}")
    return path


def test_live_the_smoke_passes_with_the_stand_in_books_and_proves_the_dead_address(
    tmp_path, monkeypatch, capsys
):
    program = _resolve_chat_binary()
    kept = _Kept()
    kept.install(monkeypatch)
    models: list = []
    real_start = smoke_mod.mock_model.start

    def start(script):
        server, url = real_start(script)
        models.append(server)
        return server, url

    monkeypatch.setattr(smoke_mod.mock_model, "start", start)
    code = smoke_mod.main([program, "--work", str(tmp_path / "trial"), "--real-build"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "smoke: PASS" in out
    # The serve check's first turn reached the stand-in model with the books tool.
    assert "smoke: serve: the stand-in model answered" in out
    assert len(kept.made) == 1 and len(models) == 1
    books = kept.made[0]
    with books.lock:
        methods = list(books.methods)
    assert "initialize" in methods and "tools/list" in methods, methods
    with models[0].lock:
        bodies = list(models[0].requests)
    first_tools = [
        (t.get("function") or {}).get("name") or t.get("name")
        for t in (bodies[0].get("tools") or [])
        if isinstance(t, dict)
    ]
    assert any(isinstance(n, str) and n.endswith(smoke_mod.BOOKS_TOOL["name"]) for n in first_tools), first_tools
    # The dead address: the plain line, and no model request.
    assert "smoke: books down: listening on" in out and "books at http://127.0.0.1:9/" in out
    assert "smoke: books down: the first turn ended with the plain line" in out
    assert "smoke: books down: the stand-in model saw no request" in out
    # Two prompts of the serve check (mock and openrouter); none from the books-down check.
    assert len(bodies) == 2, len(bodies)
    # The stand-in books stopped with the smoke.
    port = books.server_address[1]
    assert books.socket.fileno() == -1
    assert not _listens(port)
