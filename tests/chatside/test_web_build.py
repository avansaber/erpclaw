"""The build embeds the web app.

Static checks (no build): ``chatside/build.sh`` builds without
``--skip-web-ui``; ``chatside/BUILD.md`` names the web app, ``serve``,
its port, loopback and the password; ``chatside/smoke.py`` checks that
``serve`` answers ``/`` with the app and ``/api`` with the API on one
port (unit-tested here against a tiny local server).

Live checks (need ERPCLAW_CHAT_PATH, the built chat program; without it
they skip): ``serve`` with a made-up password answers ``GET /`` with
the app's HTML and ``GET /api/info`` with the password, while the same
route without the password is refused; nothing of ``serve`` listens on
an address other than loopback; and a session started through ``serve``
with our settings offers the model the books tools only.
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
import consent_stand_in  # noqa: E402
from chatside import smoke as smoke_mod  # noqa: E402

BUILD = REPO / "chatside" / "build.sh"
DOC = REPO / "chatside" / "BUILD.md"
SMOKE = REPO / "chatside" / "smoke.py"


def _made_up() -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(["build", "made", "up", "test", "only"])


def _dummy_books_entry() -> str:
    # A dummy books token for tests, built in parts like the serve value.
    return "-".join(["dummy", "entry", "for", "build", "test"])


MADE_UP = _made_up()
SERVE_START_TIMEOUT = 90.0


# ---------------------------------------------------------------------------
# Static: the build embeds the web app
# ---------------------------------------------------------------------------

def test_build_runs_without_skip_web_ui():
    text = BUILD.read_text(encoding="utf-8")
    build_lines = [line for line in text.splitlines()
                   if "bun run" in line and "packages/cli/script/build.ts" in line]
    assert build_lines, "no build.ts invocation in chatside/build.sh"
    for line in build_lines:
        assert "--skip-web-ui" not in line, line
    assert 'OPENCODE_CHANNEL="erpclaw"' in text


def test_build_doc_names_the_web_app_serve_and_the_password():
    text = " ".join(DOC.read_text(encoding="utf-8").split())
    for mark in (
        "packages/app",
        "serve",
        "one port",
        "127.0.0.1",
        "loopback",
        "never passes another hostname",
        "never started without a password",
        "OPENCODE_SERVER_PASSWORD",
        "made-up password",
    ):
        assert mark in text, mark


# ---------------------------------------------------------------------------
# The smoke's web check, against a tiny local server
# ---------------------------------------------------------------------------

APP_HTML = (
    "<!doctype html><html><head><title>t</title></head>"
    '<body><div id="root"></div></body></html>'
)


class _WebApp(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, mode: str, password: str) -> None:
        super().__init__(("127.0.0.1", 0), _WebAppHandler)
        self.mode = mode
        self.password = password


class _WebAppHandler(BaseHTTPRequestHandler):
    server: _WebApp

    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        if self.path == "/":
            self._root()
        elif self.path == "/api/info":
            self._info()
        else:
            self._send(404, "text/plain", b"nope")

    def _root(self) -> None:
        mode = self.server.mode
        if mode == "no_app":
            self._send(404, "text/plain", b"")
        elif mode == "json_root":
            self._send(200, "application/json", b"{}")
        elif mode == "no_mount":
            self._send(200, "text/html", b"<!doctype html><html><body>hi</body></html>")
        else:
            self._send(200, "text/html; charset=utf-8", APP_HTML.encode())

    def _info(self) -> None:
        want = "Basic " + base64.b64encode(f"opencode:{self.server.password}".encode()).decode()
        if self.server.mode == "api_refused" or self.headers.get("Authorization") != want:
            self._send(401, "application/json",
                       b'{"_tag":"UnauthorizedError","message":"Authentication required"}')
            return
        self._send(200, "application/json", b'{"version":"9.9-test","pid":1}')

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def _check_web_ui(mode: str) -> list[str]:
    server = _WebApp(mode, MADE_UP)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        lines: list[str] = []
        smoke_mod.check_web_ui(base, smoke_mod._Api(base, "/tmp", MADE_UP), lines.append)
        return lines
    finally:
        server.shutdown()
        server.server_close()


def test_smoke_web_check_passes_on_app_and_api():
    lines = _check_web_ui("good")
    assert any("/ answers with the app" in line for line in lines), lines
    assert any("/api answers on the same port" in line for line in lines), lines


def test_smoke_web_check_fails_without_the_app():
    with pytest.raises(smoke_mod.SmokeFail, match="GET /"):
        _check_web_ui("no_app")


def test_smoke_web_check_fails_when_root_is_not_html():
    with pytest.raises(smoke_mod.SmokeFail, match="HTML"):
        _check_web_ui("json_root")


def test_smoke_web_check_fails_without_the_mount_point():
    with pytest.raises(smoke_mod.SmokeFail, match='id="root"'):
        _check_web_ui("no_mount")


def test_smoke_web_check_fails_when_the_api_refuses():
    with pytest.raises(smoke_mod.SmokeFail, match="/api/info"):
        _check_web_ui("api_refused")


# ---------------------------------------------------------------------------
# Live: serve answers the app and the API on one port
# ---------------------------------------------------------------------------

def _resolve_chat_binary() -> str:
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _no_proxy_env(env: dict) -> dict:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(name, None)
    return env


def _start_serve(chat_path: str, trial_dir: str, password: str):
    """Start ``serve`` with no --hostname (the loopback default)."""
    env = _no_proxy_env(S.trial_env(trial_dir))
    work = os.path.join(trial_dir, "work")
    cfg = S.render(books_url="http://127.0.0.1:9/", model="mock/mock-small",
                   mock_url="http://127.0.0.1:9/")
    with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    env["OPENCODE_PASSWORD"] = password
    env["ERPCLAW_BOOKS_TOKEN"] = _dummy_books_entry()
    env["ERPCLAW_TODAY"] = "2026-11-15"
    env["TZ"] = "UTC"
    port = _free_port()
    proc = subprocess.Popen(
        [chat_path, "serve", "--port", str(port)],
        env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    base_url = None
    deadline = time.monotonic() + SERVE_START_TIMEOUT
    tail = ""
    while time.monotonic() < deadline and proc.poll() is None:
        line = proc.stdout.readline()
        if line:
            tail = (tail + line)[-2000:]
            match = re.search(r"server listening on (\S+)", line)
            if match:
                base_url = match.group(1).rstrip("/")
                break
    if base_url is None:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        pytest.fail(f"serve did not start: {tail or 'no output'}")
    return proc, base_url, port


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


def _get(url: str, password: str | None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {}
    if password is not None:
        headers["Authorization"] = "Basic " + base64.b64encode(
            f"opencode:{password}".encode()).decode()
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.headers.get("Content-Type", ""), \
                response.read(300000)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(300000)
        except Exception:
            body = b""
        return exc.code, exc.headers.get("Content-Type", ""), body


def test_serve_answers_root_and_api_on_one_port(tmp_path):
    chat_path = _resolve_chat_binary()
    proc, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        status, content_type, body = _get(base_url + "/", None)
        assert status == 200, f"GET / gave {status}"
        assert "text/html" in content_type.lower(), content_type
        lowered = body.decode("utf-8", "replace").lower()
        for mark in smoke_mod.WEB_HTML_MARKS:
            assert mark in lowered, f"GET / holds no {mark!r}"
        status, _, body = _get(base_url + "/api/info", MADE_UP)
        assert status == 200, f"GET /api/info with the password gave {status}"
        info = json.loads(body.decode("utf-8"))
        assert info.get("version"), info
        status, _, _ = _get(base_url + "/api/info", None)
        assert status == 401, f"GET /api/info without the password gave {status}"
    finally:
        _stop(proc)


# ---------------------------------------------------------------------------
# Live: nothing of serve listens off loopback
# ---------------------------------------------------------------------------

def _pids_of_tree(pid: int) -> set[int]:
    found = {pid}
    queue = [pid]
    while queue:
        current = queue.pop()
        try:
            tasks = os.listdir(f"/proc/{current}/task")
        except OSError:
            continue
        for task in tasks:
            try:
                with open(f"/proc/{current}/task/{task}/children", encoding="utf-8") as handle:
                    raw = handle.read().strip()
            except OSError:
                continue
            for word in raw.split():
                try:
                    child = int(word)
                except ValueError:
                    continue
                if child not in found:
                    found.add(child)
                    queue.append(child)
    return found


def _socket_inodes(pids: set[int]) -> set[str]:
    inodes = set()
    for pid in pids:
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                continue
            if link.startswith("socket:[") and link.endswith("]"):
                inodes.add(link[8:-1])
    return inodes


def _parse_hex_ip(raw: str) -> str:
    raw = raw.strip()
    if len(raw) == 8:
        return socket.inet_ntoa(struct.pack("<L", int(raw, 16)))
    if len(raw) == 32:
        words = [raw[i:i + 8] for i in range(0, 32, 8)]
        return socket.inet_ntop(socket.AF_INET6, b"".join(
            struct.pack(">L", int(word, 16)) for word in words))
    raise AssertionError(f"cannot parse address: {raw!r}")


def _listening_of(pids: set[int]) -> list[tuple[str, str, int]]:
    """(raw hex, parsed ip, port) of every LISTEN socket of the pids."""
    inodes = _socket_inodes(pids)
    found = []
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, encoding="utf-8") as handle:
                rows = handle.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            parts = row.split()
            if len(parts) < 10 or parts[3] != "0A" or parts[9] not in inodes:
                continue
            raw_ip, raw_port = parts[1].rsplit(":", 1)
            found.append((raw_ip, _parse_hex_ip(raw_ip), int(raw_port, 16)))
    return found


def _is_loopback(raw: str, parsed: str) -> bool:
    if parsed.startswith("127."):
        return True
    return raw.lower() in ("00000000000000000000000000000001",) or parsed == "::1"


def _outbound_ip() -> str | None:
    """This machine's outward address, without sending a packet."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 53))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def test_serve_listens_on_loopback_only(tmp_path):
    chat_path = _resolve_chat_binary()
    proc, _base_url, port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        listening = _listening_of(_pids_of_tree(proc.pid))
        assert listening, "serve holds no listening socket"
        assert any(entry[2] == port for entry in listening), \
            f"the serve port {port} is not among {listening}"
        for raw, parsed, entry_port in listening:
            assert _is_loopback(raw, parsed), \
                f"serve listens on {parsed}:{entry_port} (not loopback)"
        outward = _outbound_ip()
        if outward is not None and not outward.startswith("127."):
            refused = False
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(10)
            try:
                sock.connect((outward, port))
            except (ConnectionRefusedError, OSError):
                refused = True
            finally:
                sock.close()
            assert refused, f"serve answers on the outward address {outward}:{port}"
    finally:
        _stop(proc)


# ---------------------------------------------------------------------------
# Live: a session through serve offers the books tools only
# ---------------------------------------------------------------------------

def _tool_names(request: dict) -> list[str] | None:
    """The tool names of one recorded model request, as chatcheck reads them."""
    try:
        from tests.support import chatcheck
        names = chatcheck.request_tool_names(request)
        if names is not None:
            return names
    except Exception:
        pass
    tools = request.get("tools") if isinstance(request, dict) else None
    if not isinstance(tools, list):
        return None
    names = []
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function") if isinstance(entry.get("function"), dict) else entry
        name = function.get("name")
        if isinstance(name, str):
            names.append(name)
    return names


def _system_texts(request: dict) -> list[str]:
    try:
        from tests.support import chatcheck
        return chatcheck.system_parts_of(request)
    except Exception:
        pass
    parts = []
    messages = request.get("messages") if isinstance(request, dict) else None
    if not isinstance(messages, list):
        return parts
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
    return parts


def test_session_through_serve_offers_books_tools_only(tmp_path):
    """With our settings, the model's request holds the books tools only.

    Needs ERPCLAW_CHAT_PATH. A dummy MCP server stands in for the books
    server with one tool; the stand-in model records the request.
    """
    from tests.support import chatdrive

    from mcp.server.lowlevel import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    chat_path = _resolve_chat_binary()

    async def _list_tools(ctx, params):
        return ListToolsResult(tools=[Tool(
            name="get_metric", title="Get metric",
            description="Get a business figure.",
            input_schema={"type": "object", "properties": {
                "metric": {"type": "string"}}, "required": ["metric"]})])

    async def _call_tool(ctx, params):
        if consent_stand_in.is_check(params):
            return consent_stand_in.live_result()
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(
                {"kind": "read", "action": "get_metric", "text": "1.00",
                 "data": {"value": "1.00"}, "amounts": [], "source": None}))],
            is_error=False)

    import uvicorn

    dummy_port = _free_port()
    service = uvicorn.Server(uvicorn.Config(
        Server("dummy", on_list_tools=_list_tools, on_call_tool=_call_tool)
        .streamable_http_app(),
        host="127.0.0.1", port=dummy_port, log_level="error"))
    thread = threading.Thread(target=service.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not service.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert service.started, "the dummy MCP server did not start"

    books_url = f"http://127.0.0.1:{dummy_port}"
    mock_server, mock_url = mock_model_mod.start([{"text": "done"}])
    chat = None
    try:
        cfg = S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_url,
            books_token=_dummy_books_entry(),
            books_today="2026-11-15",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        chat.prompt(sid, "Hello.")
        assert chat.wait_idle(sid, 120), "the turn did not end"
        with mock_server.lock:
            bodies = list(mock_server.requests)
        with_messages = [body for body in bodies
                          if isinstance(body.get("messages"), list) and body["messages"]]
        assert with_messages, "the stand-in model saw no request with messages"
        for body in with_messages:
            assert _tool_names(body) == ["books_get_metric"], \
                f"the request offers {_tool_names(body)}"
        system_text = (REPO / "chatside" / "system.md").read_text(encoding="utf-8")
        first = "\n".join(_system_texts(with_messages[0]))
        assert first.startswith(system_text), "our own system text does not start the request"
    finally:
        try:
            if chat is not None:
                chat.stop()
        except Exception:
            pass
        try:
            mock_server.shutdown()
            mock_server.server_close()
        except Exception:
            pass
        service.should_exit = True
        thread.join(timeout=10)
