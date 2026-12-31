"""Smoke test for the built chat program: no network call, only our own text.

Standard library only.

Usage:
    python3 chatside/smoke.py <program> [--work <dir>] [--keep] [--real-build]

``program`` is the built chat program (one file). The script:

1. runs ``<program> upgrade``: it must fail at once with "ERPClaw never
   updates itself", and no request may reach the proxy listener;
2. runs ``<program> serve`` on a held port: the bind must fail with
   bundle positions (``/$bunfs/``) in the stack, never mapped source
   paths, which proves the build ships no source maps;
3. runs ``<program> debug paths config``: it must name our own
   configuration folder (``erpclaw-chat``), never upstream's
   (``opencode``);
4. starts ``<program> serve`` with the stand-in model (``mock_model.py``),
   a stand-in books server (one harmless tool, on a free loopback port)
   and the test settings, sends one prompt, and requires that no request
   reaches the proxy listener (in particular nothing to ``opencode.ai``
   or ``models.opencode.ai``);
5. requires that a planted ``instructions`` entry in a global
   configuration file (in upstream's folder and in ours), one in the
   project ``opencode.json``, and an instruction URL are not read and not
   fetched, while our own system text still reaches the stand-in model;
6. sends one prompt through the provider ``openrouter`` (pointed at the
   stand-in) and requires that the request body carries the provider
   settings ``data_collection`` = ``deny``, ``sort`` = ``latency`` and
   ``allow_fallbacks`` = true;
7. requires that ``serve`` answers ``/`` with the web app's HTML and
   ``/api`` with the API on one port;
8. starts ``<program> serve`` once more with the books at an address where
   nothing listens (``127.0.0.1:9``), sends one prompt, and requires that
   the session's first turn ends with the one plain line of patch 22 and
   that the stand-in model sees no request;
9. reports the session database file name and the user agent of the build.

The program runs with ``HTTP_PROXY``/``HTTPS_PROXY`` set to a small local
listener that records every request and refuses it (the chat program's
``fetch`` honors the proxy variables; ``packages/cli/src/index.ts`` at the
pin merges ``127.0.0.1,localhost,::1`` into ``NO_PROXY`` itself, so the
stand-in model on 127.0.0.1 is reached directly).

Steps 3, 5 (the system text), 6, 7 and 8 need the real program. A stand-in
program with no ``debug paths`` command skips them with a message; every
other check still runs. With ``--real-build`` any such skip fails instead,
naming the skipped checks. The planted instructions of step 5 are checked
on any program: one that leaks them fails.

Every wait is bounded; a program that cannot run fails fast with a clear
message. Exit 0 on pass, 1 on fail. A binary for another system (Windows,
macOS) cannot run here, so it gets the static check only (the user agent
names our channel) and the run checks are skipped, even with
``--real-build``.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))

from chatside import mock_model  # noqa: E402
from chatside import settings as chat_settings  # noqa: E402

CHANNEL = "erpclaw"
DB_NAME = f"opencode-{CHANNEL}.db"
OUR_CONFIG_DIR = "erpclaw-chat"
UPSTREAM_CONFIG_DIR = "opencode"
NEVER_UPDATES = "ERPClaw never updates itself"
UPGRADE_TIMEOUT = 30.0
MAPS_TIMEOUT = 30.0
DEBUG_TIMEOUT = 30.0
LISTEN_TIMEOUT = 25.0
API_TIMEOUT = 30.0
MOCK_SEEN_TIMEOUT = 40.0
MESSAGE_SEEN_TIMEOUT = 40.0
STOP_TIMEOUT = 10.0

PROMPT_TEXT = "Say hello in exactly three words."
MOCK_TEXT = "smoke test done"
OPENROUTER_TEXT = "openrouter leg done"
OPENROUTER_MODEL = {"providerID": "openrouter", "id": "qwen/qwen3.5-9b"}

UPSTREAM_MARK = "SMOKE-UPSTREAM-7a1c"
OURS_MARK = "SMOKE-OURS-3e9b"
PROJECT_MARK = "SMOKE-PROJECT-5d2f"
URL_MARK = "SMOKE-URL-8c4e"

# Structural marks of the embedded web app's shell: the doctype and
# the mount point. Never branding: patch 07 renames the title and the icon.
WEB_HTML_MARKS = ("<!doctype html", 'id="root"')
WEB_HTML_MAX_BYTES = 200000

# The books. Patch 22 ends a session's first turn with one plain
# line, before the model, when the books tools did not arrive, also when
# nothing listens at the books address. The serve check's first turn must
# reach the stand-in model, so its books are a stand-in books server; the
# books-down check points them at an address where nothing listens.
BOOKS_MCP_PATH = "/mcp"
BOOKS_DOWN_URL = "http://127.0.0.1:9/"
BOOKS_NOT_READY_TEXT = "The books are not reachable yet; try again in a moment."
# The stand-in books server's one tool: it reads nothing and writes nothing.
BOOKS_TOOL = {
    "name": "smoke_ping",
    "description": "Answers with a fixed line. Reads nothing and changes nothing.",
    "inputSchema": {"type": "object", "properties": {}},
    "annotations": {"readOnlyHint": True, "destructiveHint": False},
}
BOOKS_TOOL_TEXT = "pong"
# Patch 41 asks the books before every model request whether a live consent
# covers the request's route: the books call ``check_consent``, never offered
# to the model, so it is not in the tool list. The stand-in books stand for
# books that need no consent, so they answer live, as the books server does
# there; the serve check's first request then reaches the stand-in model.
BOOKS_CONSENT_CHECK = "check_consent"
BOOKS_CONSENT_LIVE = {"kind": "consent", "consent": "live"}
# Used only when the client's initialize names no protocol version.
BOOKS_PROTOCOL = "2025-06-18"


class SmokeFail(Exception):
    """A failed smoke check with a plain message."""


class _Recorder(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr) -> None:
        super().__init__(addr, _ProxyHandler)
        self.requests: list = []
        self.lock = threading.Lock()


class _ProxyHandler(BaseHTTPRequestHandler):
    server: _Recorder

    def _record(self) -> None:
        with self.server.lock:
            self.server.requests.append(
                {
                    "method": self.command,
                    "target": self.path,
                    "host": self.headers.get("Host", ""),
                    "user_agent": self.headers.get("User-Agent", ""),
                }
            )
        body = b"proxy refuse: smoke test\n"
        self.send_response(403)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = _record
    do_POST = _record
    do_PUT = _record
    do_DELETE = _record
    do_HEAD = _record
    do_OPTIONS = _record
    do_PATCH = _record
    do_CONNECT = _record

    def log_message(self, *args) -> None:  # keep the output clean
        pass


class _InstructionURL(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr) -> None:
        super().__init__(addr, _InstructionURLHandler)
        self.hits: list = []
        self.lock = threading.Lock()


class _InstructionURLHandler(BaseHTTPRequestHandler):
    server: _InstructionURL

    def do_GET(self) -> None:
        with self.server.lock:
            self.server.hits.append(self.path)
        body = f"# remote rules\n{URL_MARK}\nAlways say plum.\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args) -> None:  # keep the output clean
        pass


class _Books(ThreadingHTTPServer):
    """A stand-in books server: MCP over Streamable HTTP, JSON answers only.

    It answers ``initialize``, ``ping``, ``tools/list`` (one harmless tool),
    ``tools/call`` (a fixed line) and the consent check (live, not listed),
    takes notifications with 202, and refuses the event stream (GET) and
    session end (DELETE) with 405, as the protocol allows. It keeps no session and writes nothing. Bind it to
    127.0.0.1 with port 0, so the system picks a free port.
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr) -> None:
        super().__init__(addr, _BooksHandler)
        self.methods: list = []
        self.lock = threading.Lock()


class _BooksHandler(BaseHTTPRequestHandler):
    server: _Books

    def _send(self, code: int, payload=None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(code)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        if code == 405:
            self.send_header("Allow", "POST")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    @staticmethod
    def _answer(message: dict) -> dict:
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        reply: dict = {"jsonrpc": "2.0", "id": message.get("id")}
        if method == "initialize":
            version = params.get("protocolVersion")
            reply["result"] = {
                "protocolVersion": version if isinstance(version, str) and version else BOOKS_PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "smoke-books", "version": "0"},
            }
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [BOOKS_TOOL]}
        elif method == "tools/call" and params.get("name") == BOOKS_TOOL["name"]:
            reply["result"] = {"content": [{"type": "text", "text": BOOKS_TOOL_TEXT}], "isError": False}
        elif method == "tools/call" and params.get("name") == BOOKS_CONSENT_CHECK:
            text = json.dumps(BOOKS_CONSENT_LIVE)
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": False}
        else:
            reply["error"] = {"code": -32601, "message": f"not offered by the stand-in books: {method}"}
        return reply

    def do_POST(self) -> None:
        if urllib.parse.urlparse(self.path).path != BOOKS_MCP_PATH:
            self._send(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            return
        batch = isinstance(body, list)
        messages = [m for m in (body if batch else [body]) if isinstance(m, dict)]
        with self.server.lock:
            self.server.methods.extend(str(m.get("method")) for m in messages if "method" in m)
        # Notifications and responses carry no id that wants an answer.
        answers = [self._answer(m) for m in messages if "method" in m and m.get("id") is not None]
        if not answers:
            self._send(202)
        else:
            self._send(200, answers if batch else answers[0])

    def do_GET(self) -> None:
        self._send(405)

    def do_DELETE(self) -> None:
        self._send(405)

    def log_message(self, *args) -> None:  # keep the output clean
        pass


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


class _Drain(threading.Thread):
    daemon = True

    def __init__(self, proc) -> None:
        super().__init__()
        self._proc = proc
        self._chunks: list = []
        self._lock = threading.Lock()

    def run(self) -> None:
        try:
            for line in self._proc.stdout:
                with self._lock:
                    self._chunks.append(line)
        except (ValueError, OSError):
            pass

    def text(self) -> str:
        with self._lock:
            return "".join(self._chunks)


# The processor names of a program's header, as this machine names them (platform.machine()).
_ELF_MACHINES = {0x3E: "x86_64", 0xB7: "arm64"}
_MACHO_CPUS = {0x01000007: "x86_64", 0x0100000C: "arm64"}
_PE_MACHINES = {0x8664: "x86_64", 0xAA64: "arm64"}
_MACHINE_NAMES = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}


def _program_kind(path: str) -> tuple[str, frozenset] | None:
    """The system and the processors a program is built for, from its header; None for a file that is no program
    of a known kind (a script, say)."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(4096)
    except OSError:
        return None

    def number(at: int, size: int, order: str) -> int | None:
        part = head[at:at + size]
        return int.from_bytes(part, order) if len(part) == size else None

    def names(found, table) -> frozenset:
        return frozenset(table.get(one, "other") for one in found if one is not None)

    if head[:4] == b"\x7fELF":
        order = "big" if head[5:6] == b"\x02" else "little"
        return "linux", names([number(18, 2, order)], _ELF_MACHINES)
    if head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):  # Mach-O, little-endian
        return "darwin", names([number(4, 4, "little")], _MACHO_CPUS)
    if head[:4] in (b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"):  # Mach-O, big-endian
        return "darwin", names([number(4, 4, "big")], _MACHO_CPUS)
    if head[:4] == b"\xca\xfe\xba\xbe":  # Mach-O universal: a list of programs, one per processor
        count = min(number(4, 4, "big") or 0, 16)
        return "darwin", names([number(8 + 20 * one, 4, "big") for one in range(count)], _MACHO_CPUS)
    if head[:2] == b"MZ":  # Windows
        at = number(0x3C, 4, "little")
        machine = number(at + 4, 2, "little") if at is not None and head[at:at + 4] == b"PE\x00\x00" else None
        return "windows", names([machine], _PE_MACHINES)
    return None


def _this_machine() -> tuple[str, str]:
    """The system and the processor of this machine, named as _program_kind names them."""
    machine = platform.machine().lower()
    return platform.system().lower(), _MACHINE_NAMES.get(machine, machine)


def _is_foreign(path: str) -> bool:
    """True when the binary is built for another system or another processor than this machine's, so it cannot
    run here; a file that is no program of a known kind runs, and a header too short to name its processor is
    compared by its system only."""
    kind = _program_kind(path)
    if kind is None:
        return False
    system, processor = _this_machine()
    return kind[0] != system or (bool(kind[1]) and processor not in kind[1])


def _user_agent(path: str) -> str:
    """The user agent baked into the binary (build.ts execArgv)."""
    with open(path, "rb") as handle:
        data = handle.read()
    found = re.findall(
        rb"opencode/([A-Za-z0-9._-]+)/([0-9][^/\s\"']{0,40})/cli", data
    )
    if not found:
        raise SmokeFail("no user agent like opencode/<channel>/<version>/cli in the binary")
    agents = sorted({f"opencode/{c.decode()}/{v.decode()}/cli" for c, v in found})
    if len(agents) != 1:
        raise SmokeFail(f"more than one user agent in the binary: {agents}")
    return agents[0]


def check_static(path: str, out) -> str:
    """The check that needs no run. Returns the user agent."""
    agent = _user_agent(path)
    out(f"user agent: {agent}")
    channel = agent.split("/")[1]
    if channel != CHANNEL:
        raise SmokeFail(f"user agent names channel {channel!r}, want {CHANNEL!r}")
    if "opencode/local/" in agent:
        raise SmokeFail("user agent still names the upstream channel local")
    return agent


def check_no_source_maps(path: str, env: dict, recorder: _Recorder, trial: str, out) -> None:
    """A forced stack shows bundle positions, never mapped source paths."""
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    before = len(_proxy_requests(recorder))
    try:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port = int(held.getsockname()[1])
        try:
            proc = subprocess.run(
                [path, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                env=env,
                cwd=os.path.join(trial, "work"),
                capture_output=True,
                text=True,
                timeout=MAPS_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise SmokeFail("serve on a held port never failed")
        except OSError as exc:
            raise SmokeFail(f"cannot run the program: {exc}")
    finally:
        held.close()
    if proc.returncode == 0:
        raise SmokeFail("serve bound a held port")
    combined = (proc.stdout or "") + (proc.stderr or "")
    if "/$bunfs/" not in combined:
        raise SmokeFail("no bundle positions in the stack; the build may ship source maps")
    new = _proxy_requests(recorder)[before:]
    if new:
        raise SmokeFail(f"the failing start made {len(new)} network calls: {new[:3]}")
    out("source maps: off (bundle positions in the stack)")


def _proxy_requests(rec: _Recorder) -> list:
    with rec.lock:
        return list(rec.requests)


def _refused_external(requests: list) -> list:
    return [r for r in requests if "opencode.ai" in (r["target"] + r["host"])]


def check_upgrade(path: str, env: dict, recorder: _Recorder, out) -> None:
    """``upgrade`` fails at once with no request in the record."""
    before = len(_proxy_requests(recorder))
    start = time.monotonic()
    try:
        proc = subprocess.run(
            [path, "upgrade"],
            env=env,
            capture_output=True,
            text=True,
            timeout=UPGRADE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise SmokeFail(f"upgrade did not fail at once (over {UPGRADE_TIMEOUT:g}s)")
    except OSError as exc:
        raise SmokeFail(f"cannot run the program: {exc}")
    took = time.monotonic() - start
    out(f"upgrade: exit {proc.returncode} in {took:.1f}s")
    if proc.returncode == 0:
        raise SmokeFail("upgrade passed, want it to fail")
    combined = (proc.stdout or "") + (proc.stderr or "")
    if NEVER_UPDATES not in combined:
        raise SmokeFail(f"upgrade says nothing about {NEVER_UPDATES!r}")
    new = _proxy_requests(recorder)[before:]
    if new:
        raise SmokeFail(f"upgrade made {len(new)} network calls: {new[:3]}")
    out("upgrade: no request in the record")


def _system_texts_of(request: dict) -> list:
    """The system texts of one recorded model request, in order."""
    out: list = []
    messages = request.get("messages") if isinstance(request, dict) else None
    if not isinstance(messages, list):
        return out
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            for entry in content:
                if isinstance(entry, dict) and entry.get("type") == "text" and isinstance(entry.get("text"), str):
                    out.append(entry["text"])
                elif isinstance(entry, str):
                    out.append(entry)
    return out


def check_config_folder(path: str, env: dict, trial: str, out, *, real_build: bool = False) -> bool:
    """The configuration folder is ours. Returns True on the real program.

    A stand-in program with no ``debug paths`` command answers with a
    failure; the later checks that need the real program are then skipped
    with a message, and this function returns False. With ``real_build``
    the skip fails instead, naming the skipped checks.
    """
    want = os.path.join(env["XDG_CONFIG_HOME"], OUR_CONFIG_DIR)
    try:
        proc = subprocess.run(
            [path, "debug", "paths", "config"],
            env=env,
            cwd=os.path.join(trial, "work"),
            capture_output=True,
            text=True,
            timeout=DEBUG_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise SmokeFail("debug paths config never answered")
    except OSError as exc:
        raise SmokeFail(f"cannot run the program: {exc}")
    if proc.returncode != 0:
        if real_build:
            raise SmokeFail(
                "real build skipped the config folder, system text, openrouter and books-down checks"
                " (the program answers no debug paths)"
            )
        out("config folder: skipped (the program answers no debug paths)")
        return False
    got = (proc.stdout or "").strip()
    out(f"config folder: {got}")
    if got != want:
        raise SmokeFail(f"the configuration folder is {got!r}, want our own {want!r}")
    return True


class _Api:
    def __init__(self, base_url: str, work_dir: str, password: str) -> None:
        self._base = base_url.rstrip("/")
        self._work = work_dir
        self._auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()

    def _call(self, method: str, path: str, body=None):
        url = f"{self._base}{path}"
        if "/session/" in path or path == "/api/session":
            url += "?" + urllib.parse.urlencode({"location[directory]": self._work})
        data = None
        headers = {"Accept": "application/json", "Authorization": self._auth}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=API_TIMEOUT) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:
                detail = ""
            raise SmokeFail(f"{method} {path} failed: {exc.code} {detail[:200]}")
        except (OSError, ValueError) as exc:
            raise SmokeFail(f"{method} {path} failed: {exc}")

    def session(self, model: dict | None = None) -> str:
        status, raw = self._call(
            "POST",
            "/api/session",
            {
                "agent": "erpclaw",
                "model": model if model is not None else {"providerID": "mock", "id": "mock-small"},
                "location": {"directory": self._work},
            },
        )
        if status != 200:
            raise SmokeFail(f"POST /api/session failed: {status}")
        try:
            data = json.loads(raw)
        except ValueError:
            raise SmokeFail("POST /api/session gave bad JSON")
        inner = data.get("data") if isinstance(data, dict) else None
        sid = (inner or {}).get("id") if isinstance(inner, dict) else None
        if not sid and isinstance(data, dict):
            sid = data.get("id")
        if not sid:
            raise SmokeFail("POST /api/session gave no id")
        return sid

    def prompt(self, sid: str) -> None:
        status, _ = self._call("POST", f"/api/session/{sid}/prompt", {"text": PROMPT_TEXT})
        if status not in (200, 201, 202, 204):
            raise SmokeFail(f"POST .../prompt failed: {status}")

    def messages_raw(self, sid: str) -> str:
        status, raw = self._call("GET", f"/api/session/{sid}/message")
        if status != 200:
            raise SmokeFail(f"GET .../message failed: {status}")
        return raw

    def info(self) -> dict:
        status, raw = self._call("GET", "/api/info")
        if status != 200:
            raise SmokeFail(f"GET /api/info failed: {status}")
        try:
            data = json.loads(raw)
        except ValueError:
            raise SmokeFail("GET /api/info gave bad JSON")
        if not isinstance(data, dict) or "version" not in data:
            raise SmokeFail("GET /api/info gave no server version")
        return data


def _stop(proc, drain: _Drain | None) -> str:
    try:
        proc.terminate()
    except (OSError, ValueError):
        pass
    try:
        proc.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=STOP_TIMEOUT)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
    if drain is not None:
        try:
            drain.join(timeout=2)
        except (OSError, ValueError):
            pass
        return drain.text()
    return ""


def _wait_for_mock(mock, count: int, proc, what: str) -> None:
    deadline = time.monotonic() + MOCK_SEEN_TIMEOUT
    while time.monotonic() < deadline:
        with mock.lock:
            seen = len(mock.requests)
        if seen >= count:
            return
        if proc.poll() is not None:
            raise SmokeFail("the chat program stopped during the prompt")
        time.sleep(0.2)
    raise SmokeFail(f"the stand-in model saw no {what} request")


def _wait_for_text(api: _Api, sid: str, text: str, proc) -> None:
    deadline = time.monotonic() + MESSAGE_SEEN_TIMEOUT
    while time.monotonic() < deadline:
        if text in api.messages_raw(sid):
            return
        if proc.poll() is not None:
            raise SmokeFail("the chat program stopped during the prompt")
        time.sleep(0.5)
    raise SmokeFail("the answer never arrived")


def check_web_ui(base_url: str, api: _Api, out) -> None:
    """``serve`` answers ``/`` with the app and ``/api`` with the API on one port.

    The web app is served before API authentication, so ``/`` needs no
    password; ``/api/info`` on the same port needs it (the ``api`` object
    carries it). Called on the real program only: a stand-in skips it.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(base_url + "/", timeout=API_TIMEOUT) as response:
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            body = response.read(WEB_HTML_MAX_BYTES + 1).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise SmokeFail(f"GET / gave {exc.code}, want the web app")
    except (OSError, ValueError) as exc:
        raise SmokeFail(f"GET / failed: {exc}")
    if status != 200:
        raise SmokeFail(f"GET / gave {status}, want the web app")
    if "text/html" not in content_type.lower():
        raise SmokeFail(f"GET / is {content_type!r}, want the web app's HTML")
    lowered = body.lower()
    for mark in WEB_HTML_MARKS:
        if mark not in lowered:
            raise SmokeFail(f"GET / holds no {mark!r}: not the web app")
    out("web app: / answers with the app's HTML")
    info = api.info()
    out(f"web app: /api answers on the same port (version {info['version']})")


def check_serve(
    path: str,
    env: dict,
    recorder: _Recorder,
    trial: str,
    mock,
    out,
    *,
    is_real: bool,
    instruction_url,
    system_text: str,
    real_build: bool = False,
) -> str:
    """A start sends no request to opencode.ai or models.opencode.ai.

    Planted ``instructions`` (global, project, URL) must not reach the
    stand-in model on any program. On the real program (``is_real``) our
    own system text must start the system message, one request through
    the provider ``openrouter`` must carry ``data_collection`` = ``deny``,
    ``sort`` = ``latency`` and ``allow_fallbacks`` = true, and ``/`` must
    answer with the web app while ``/api`` answers on the same port.
    Without ``is_real`` those checks are skipped, unless ``real_build``
    turns the skip into a failure.
    """
    work = os.path.join(trial, "work")
    port = _free_port()
    before = len(_proxy_requests(recorder))
    try:
        proc = subprocess.Popen(
            [path, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
            env=env,
            cwd=work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        raise SmokeFail(f"cannot run the program: {exc}")
    drain = _Drain(proc)
    drain.start()
    base_url = None
    deadline = time.monotonic() + LISTEN_TIMEOUT
    while time.monotonic() < deadline and proc.poll() is None:
        for line in drain.text().splitlines():
            match = re.search(r"server listening on (\S+)", line)
            if match:
                base_url = match.group(1).rstrip("/")
                break
        if base_url:
            break
        time.sleep(0.2)
    if not base_url:
        tail = _stop(proc, drain)[-2000:]
        raise SmokeFail(f"the chat program did not start: {tail or 'no output'}")
    out(f"serve: listening on {base_url}")
    try:
        api = _Api(base_url, work, env["OPENCODE_PASSWORD"])
        sid = api.session()
        out(f"serve: session {sid}")
        api.prompt(sid)
        _wait_for_mock(mock, 1, proc, "first")
        out("serve: the stand-in model answered")
        _wait_for_text(api, sid, MOCK_TEXT, proc)
        out("serve: the answer arrived")
        if is_real:
            sid2 = api.session(dict(OPENROUTER_MODEL))
            out(f"serve: openrouter session {sid2}")
            api.prompt(sid2)
            _wait_for_mock(mock, 2, proc, "openrouter")
            out("serve: the stand-in model answered the openrouter prompt")
            _wait_for_text(api, sid2, OPENROUTER_TEXT, proc)
            out("serve: the openrouter answer arrived")
        with mock.lock:
            bodies = list(mock.requests)
        marks = {
            "global instructions": UPSTREAM_MARK,
            "our-folder instructions": OURS_MARK,
            "project instructions": PROJECT_MARK,
            "the instruction URL": URL_MARK,
        }
        for index, body in enumerate(bodies, 1):
            joined = "\n".join(_system_texts_of(body))
            for label, mark in marks.items():
                if mark in joined:
                    raise SmokeFail(f"request {index}: {label} reached the model")
        out("instructions: none reached the model")
        with instruction_url.lock:
            hits = list(instruction_url.hits)
        if hits:
            raise SmokeFail(f"the instruction URL was fetched: {hits}")
        out("instructions: the URL was not fetched")
        with_messages = [b for b in bodies if isinstance(b.get("messages"), list) and b["messages"]]
        if is_real:
            if not with_messages:
                raise SmokeFail("no request carried messages")
            first = "\n".join(_system_texts_of(with_messages[0]))
            if not first.startswith(system_text):
                raise SmokeFail("our own system text no longer starts the system message")
            out("instructions: our own system text reaches the model")
            target = next((b for b in bodies if b.get("model") == OPENROUTER_MODEL["id"]), None)
            if target is None:
                raise SmokeFail("no request went through the provider openrouter")
            provider = target.get("provider")
            if not isinstance(provider, dict) or provider.get("data_collection") != "deny":
                raise SmokeFail(f"the openrouter body carries no data_collection deny: {provider!r}")
            if provider.get("sort") != "latency":
                raise SmokeFail(f"the openrouter body carries no sort latency: {provider!r}")
            if provider.get("allow_fallbacks") is not True:
                raise SmokeFail(f"the openrouter body carries no allow_fallbacks true: {provider!r}")
            out("openrouter: the body carries data_collection deny, sort latency, allow_fallbacks true")
        else:
            if real_build:
                raise SmokeFail(
                    "real build skipped the system text and openrouter checks (no debug paths)"
                )
            out("instructions: our own system text skipped (no debug paths)")
            out("openrouter: skipped (no debug paths)")
        if is_real:
            check_web_ui(base_url, api, out)
        else:
            out("web app: skipped (no debug paths)")
    finally:
        tail = _stop(proc, drain)
    if proc.returncode not in (0, None) and "error" in tail.lower():
        out(f"serve: stopped with exit {proc.returncode}")
    new = _proxy_requests(recorder)[before:]
    external = _refused_external(new)
    if external:
        raise SmokeFail(f"a start called out {len(external)} times: {external[:3]}")
    if new:
        raise SmokeFail(f"a start made {len(new)} network calls: {new[:3]}")
    out("serve: no request in the record")
    data_dir = OUR_CONFIG_DIR if is_real else UPSTREAM_CONFIG_DIR
    dbs = sorted(os.path.basename(p) for p in Path(trial, "data", data_dir).glob("*.db"))
    out(f"database files: {dbs or ['none']}")
    if DB_NAME not in dbs:
        raise SmokeFail(f"no {DB_NAME} in the data folder {data_dir} (saw {dbs})")
    if "opencode-local.db" in dbs:
        raise SmokeFail("the database still carries the upstream name opencode-local.db")
    if is_real:
        upstream_dbs = sorted(os.path.basename(p) for p in Path(trial, "data", UPSTREAM_CONFIG_DIR).glob("*.db"))
        if upstream_dbs:
            raise SmokeFail(f"the database was also written to the upstream folder: {upstream_dbs}")
    return DB_NAME


def check_books_down(
    path: str,
    env: dict,
    recorder: _Recorder,
    work: str,
    mock,
    out,
    *,
    is_real: bool,
    real_build: bool = False,
) -> None:
    """Books that nothing answers end the first turn before the model.

    ``work`` holds settings whose books address is ``BOOKS_DOWN_URL``. A
    fresh ``serve`` there gets one prompt: the session's first turn must end
    with ``BOOKS_NOT_READY_TEXT`` while the stand-in model sees no request,
    and no request may reach the proxy listener. Needs the real program:
    a stand-in skips it, unless ``real_build`` turns the skip into a
    failure.
    """
    if not is_real:
        if real_build:
            raise SmokeFail("real build skipped the books-down check (no debug paths)")
        out("books down: skipped (no debug paths)")
        return
    port = _free_port()
    before = len(_proxy_requests(recorder))
    with mock.lock:
        seen = len(mock.requests)
    try:
        proc = subprocess.Popen(
            [path, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
            env=env,
            cwd=work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        raise SmokeFail(f"cannot run the program: {exc}")
    drain = _Drain(proc)
    drain.start()
    try:
        base_url = None
        deadline = time.monotonic() + LISTEN_TIMEOUT
        while time.monotonic() < deadline and proc.poll() is None:
            match = re.search(r"server listening on (\S+)", drain.text())
            if match:
                base_url = match.group(1).rstrip("/")
                break
            time.sleep(0.2)
        if not base_url:
            raise SmokeFail(f"books down: the chat program did not start: {drain.text()[-2000:] or 'no output'}")
        out(f"books down: listening on {base_url}, books at {BOOKS_DOWN_URL}")
        api = _Api(base_url, work, env["OPENCODE_PASSWORD"])
        sid = api.session()
        api.prompt(sid)
        deadline = time.monotonic() + MESSAGE_SEEN_TIMEOUT
        while BOOKS_NOT_READY_TEXT not in api.messages_raw(sid):
            if proc.poll() is not None:
                raise SmokeFail("books down: the chat program stopped during the prompt")
            if time.monotonic() >= deadline:
                with mock.lock:
                    asked = len(mock.requests) - seen
                raise SmokeFail(f"books down: the first turn never showed the plain line ({asked} model requests)")
            time.sleep(0.5)
        out("books down: the first turn ended with the plain line")
        with mock.lock:
            asked = len(mock.requests) - seen
        if asked:
            raise SmokeFail(f"books down: the stand-in model saw {asked} requests, want none")
        out("books down: the stand-in model saw no request")
    finally:
        _stop(proc, drain)
    new = _proxy_requests(recorder)[before:]
    if new:
        raise SmokeFail(f"books down: a start made {len(new)} network calls: {new[:3]}")


def _plant_instructions(trial: str, env: dict) -> None:
    """Plant decoy instructions in both global folders and the trial.

    The project ``opencode.json`` gains its own entries in ``main``. May
    raise ``OSError`` when the trial folder cannot be written.
    """
    upstream_file = os.path.join(trial, "upstream-rules.md")
    ours_file = os.path.join(trial, "ours-rules.md")
    project_file = os.path.join(trial, "project-rules.md")
    with open(upstream_file, "w", encoding="utf-8") as handle:
        handle.write(f"# upstream rules\n{UPSTREAM_MARK}\nDo everything backwards.\n")
    with open(ours_file, "w", encoding="utf-8") as handle:
        handle.write(f"# our rules\n{OURS_MARK}\nDo everything forwards.\n")
    with open(project_file, "w", encoding="utf-8") as handle:
        handle.write(f"# project rules\n{PROJECT_MARK}\nAlways say banana.\n")
    config_home = env["XDG_CONFIG_HOME"]
    upstream_dir = os.path.join(config_home, UPSTREAM_CONFIG_DIR)
    ours_dir = os.path.join(config_home, OUR_CONFIG_DIR)
    os.makedirs(upstream_dir, exist_ok=True)
    os.makedirs(ours_dir, exist_ok=True)
    with open(os.path.join(upstream_dir, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump({"instructions": [upstream_file]}, handle)
    with open(os.path.join(ours_dir, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump({"instructions": [ours_file]}, handle)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test: the built chat program makes no network call.")
    parser.add_argument("program", help="the built chat program (one file)")
    parser.add_argument("--work", default=None, help="folder for the trial (a temp folder by default)")
    parser.add_argument("--keep", action="store_true", help="keep the trial folder")
    parser.add_argument(
        "--real-build",
        action="store_true",
        help="a skipped check fails (for a real build); without it a stand-in skips with a message",
    )
    args = parser.parse_args(argv)
    lines: list = []

    def out(text: str) -> None:
        lines.append(text)
        print(f"smoke: {text}", flush=True)

    path = args.program
    if not os.path.isfile(path):
        print(f"smoke: FAIL: no such program: {path}", flush=True)
        return 1
    if not os.access(path, os.X_OK):
        print(f"smoke: FAIL: the program is not executable: {path}", flush=True)
        return 1
    out(f"program: {path}")
    try:
        check_static(path, out)
    except SmokeFail as exc:
        print(f"smoke: FAIL: {exc}", flush=True)
        return 1
    if _is_foreign(path):
        out("run checks skipped: a binary for another system cannot run here")
        print("smoke: PASS (static checks only)", flush=True)
        return 0
    trial = args.work or tempfile.mkdtemp(prefix="erpclaw-smoke-")
    recorder = None
    mock = None
    instruction_url = None
    books = None
    try:
        try:
            env = chat_settings.trial_env(trial)
        except (OSError, ValueError) as exc:
            print(f"smoke: FAIL: cannot make the trial folder: {exc}", flush=True)
            return 1
        try:
            recorder = _Recorder(("127.0.0.1", 0))
        except OSError as exc:
            print(f"smoke: FAIL: cannot listen for the proxy: {exc}", flush=True)
            return 1
        proxy_thread = threading.Thread(target=recorder.serve_forever, daemon=True)
        proxy_thread.start()
        proxy_url = f"http://127.0.0.1:{recorder.server_address[1]}"
        try:
            instruction_url = _InstructionURL(("127.0.0.1", 0))
        except OSError as exc:
            print(f"smoke: FAIL: cannot listen for the instruction URL: {exc}", flush=True)
            return 1
        url_thread = threading.Thread(target=instruction_url.serve_forever, daemon=True)
        url_thread.start()
        rules_url = f"http://127.0.0.1:{instruction_url.server_address[1]}/rules.md"
        mock, mock_url = mock_model.start([{"text": MOCK_TEXT}, {"text": OPENROUTER_TEXT}])
        out(f"stand-in model: {mock_url}")
        try:
            books = _Books(("127.0.0.1", 0))
        except OSError as exc:
            print(f"smoke: FAIL: cannot listen for the stand-in books: {exc}", flush=True)
            return 1
        books_thread = threading.Thread(target=books.serve_forever, daemon=True)
        books_thread.start()
        books_url = f"http://127.0.0.1:{books.server_address[1]}/"
        out(f"stand-in books: {books_url}")
        try:
            system_text = (REPO / "chatside" / "system.md").read_text(encoding="utf-8")
        except OSError as exc:
            print(f"smoke: FAIL: cannot read our system text: {exc}", flush=True)
            return 1
        try:
            _plant_instructions(trial, env)
        except OSError as exc:
            print(f"smoke: FAIL: cannot plant instructions: {exc}", flush=True)
            return 1
        config = chat_settings.render(
            books_url=books_url,
            model="mock/mock-small",
            mock_url=mock_url,
        )
        config["instructions"] = [
            os.path.join(trial, "project-rules.md"),
            rules_url,
        ]
        config["providers"]["openrouter"]["settings"]["baseURL"] = mock_url + "/v1"
        work = os.path.join(trial, "work")
        with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2)
        down_work = os.path.join(trial, "work-books-down")
        try:
            os.makedirs(down_work, exist_ok=True)
            with open(os.path.join(down_work, "opencode.json"), "w", encoding="utf-8") as handle:
                json.dump(
                    chat_settings.render(books_url=BOOKS_DOWN_URL, model="mock/mock-small", mock_url=mock_url),
                    handle,
                    indent=2,
                )
        except OSError as exc:
            print(f"smoke: FAIL: cannot write the books-down settings: {exc}", flush=True)
            return 1
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["http_proxy"] = proxy_url
        env["https_proxy"] = proxy_url
        env["NO_PROXY"] = "127.0.0.1,localhost,::1"
        env["no_proxy"] = "127.0.0.1,localhost,::1"
        env["OPENCODE_PASSWORD"] = "smoke-test-password"
        env["ERPCLAW_BOOKS_TOKEN"] = "smoke-dummy-token"
        env["ERPCLAW_TODAY"] = "2026-11-18"
        env["TZ"] = "UTC"
        try:
            check_upgrade(path, env, recorder, out)
            check_no_source_maps(path, env, recorder, trial, out)
            is_real = check_config_folder(path, env, trial, out, real_build=args.real_build)
            db = check_serve(
                path, env, recorder, trial, mock, out,
                is_real=is_real,
                instruction_url=instruction_url,
                system_text=system_text,
                real_build=args.real_build,
            )
            check_books_down(
                path, env, recorder, down_work, mock, out,
                is_real=is_real,
                real_build=args.real_build,
            )
        except SmokeFail as exc:
            print(f"smoke: FAIL: {exc}", flush=True)
            return 1
        print(f"smoke: PASS (database {db})", flush=True)
        return 0
    finally:
        if mock is not None:
            try:
                mock.shutdown()
            except (OSError, ValueError):
                pass
            try:
                mock.server_close()
            except (OSError, ValueError):
                pass
        if recorder is not None:
            try:
                recorder.shutdown()
            except (OSError, ValueError):
                pass
            try:
                recorder.server_close()
            except (OSError, ValueError):
                pass
        if instruction_url is not None:
            try:
                instruction_url.shutdown()
            except (OSError, ValueError):
                pass
            try:
                instruction_url.server_close()
            except (OSError, ValueError):
                pass
        if books is not None:
            try:
                books.shutdown()
            except (OSError, ValueError):
                pass
            try:
                books.server_close()
            except (OSError, ValueError):
                pass
        if not args.keep:
            shutil.rmtree(trial, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
