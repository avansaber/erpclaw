"""The one-origin proxy from the chat server to the books server's JSON routes.

The chat server forwards ``/books/<route>`` to the books server on loopback,
with the path after ``/books`` unchanged: an allow list of the JSON routes
only (each with its method), a fixed loopback target from ``ERPCLAW_BOOKS_URL``,
no forwarded header added, the chat sign-in never passed on, and no log line
holding a page token. The chat server's own sign-in does not guard ``/books/...``;
the books server's own sign-in does.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import settings as S  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "12-erpclaw-books-proxy.patch"
PATCHES_README = PATCHES / "README.md"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

PROXY_FILES = [
    "packages/cli/src/server-process.ts",
    "packages/cli/src/services/books-proxy.ts",
    "packages/cli/src/services/books-proxy.test.ts",
]

SERVE_START_TIMEOUT = 90.0


def _made_up() -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(["proxy", "made", "up", "test", "only"])


def _dummy_books_entry() -> str:
    # A dummy books token for tests, built in parts like the serve value.
    return "-".join(["dummy", "entry", "for", "proxy", "test"])


MADE_UP = _made_up()


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


# ---------------------------------------------------------------------------
# The patch file
# ---------------------------------------------------------------------------

def test_patch_exists_and_wires_serve():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "12-erpclaw-books-proxy.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in PROXY_FILES:
        assert name in r.stdout, r.stdout


def test_patches_readme_names_the_new_patch():
    lines = [line for line in PATCHES_README.read_text(encoding="utf-8").splitlines()
             if PATCH.name in line]
    assert len(lines) == 1, lines
    assert "proxy" in lines[0]


def _resolve_source_dir():
    raw = os.environ.get("OPENCODE_SRC_DIR") or str(Path.home() / "v3" / "opencode-src")
    src = Path(raw).expanduser()
    if not src.is_dir():
        pytest.skip(f"opencode source folder is missing: {src}")
    if not (src / ".git").exists():
        pytest.skip(f"opencode source folder is not a git checkout: {src}")
    r = subprocess.run(["git", "-C", str(src), "cat-file", "-t", PIN],
                       capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != "commit":
        pytest.skip(f"pin {PIN} is absent from opencode source folder: {src}")
    return src


def test_patch_applies_after_the_other_patches(tmp_path):
    src = _resolve_source_dir()
    dst = tmp_path / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])


# ---------------------------------------------------------------------------
# The module's bun unit tests, on a patched copy of the pinned source
# ---------------------------------------------------------------------------

def _bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    candidate = Path.home() / ".bun" / "bin" / "bun"
    if candidate.is_file():
        return str(candidate)
    pytest.skip("bun is missing: the module unit tests need it")


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    """A copy of the pinned source with every patch applied and deps installed."""
    src = _resolve_source_dir()
    bun = _bun()
    dst = tmp_path_factory.mktemp("opencode-books-proxy") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(bun) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=str(dst),
                       capture_output=True, text=True, timeout=600, env=env)
    assert r.returncode == 0, f"bun install failed: {r.stderr.strip()[-2000:]}"
    return dst


def test_bun_unit_tests_pass(patched_tree):
    bun = _bun()
    assert (patched_tree / "packages" / "cli" / "src" / "services" / "books-proxy.test.ts").is_file()
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(bun) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "test", "src/services/books-proxy.test.ts"],
                       cwd=str(patched_tree / "packages" / "cli"),
                       capture_output=True, text=True, timeout=300, env=env)
    # Bun reports to stderr when piped; the header alone goes to stdout.
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out[-4000:]}"
    assert "0 fail" in out, out[-2000:]


# ---------------------------------------------------------------------------
# Live: serve with a stub books server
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


class _Drain(threading.Thread):
    """Collect every line of a process's output, for the leak checks."""

    def __init__(self, proc) -> None:
        super().__init__(daemon=True)
        self._proc = proc
        self._lines: list[str] = []
        self._lock = threading.Lock()

    def run(self) -> None:
        try:
            for line in self._proc.stdout:
                with self._lock:
                    self._lines.append(line)
        except Exception:
            pass

    def text(self) -> str:
        with self._lock:
            return "".join(self._lines)


def _start_serve(chat_path: str, trial_dir: str, password: str, books_url: str | None):
    """Start ``serve`` on loopback; ``books_url`` None means no setting."""
    env = _no_proxy_env(S.trial_env(trial_dir))
    work = os.path.join(trial_dir, "work")
    cfg = S.render(books_url="http://127.0.0.1:9/", model="mock/mock-small",
                   mock_url="http://127.0.0.1:9/")
    with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    env["OPENCODE_PASSWORD"] = password
    # Serve logs to a file; this also prints each line, for the leak checks.
    env["OPENCODE_PRINT_LOGS"] = "1"
    if books_url is None:
        env.pop("ERPCLAW_BOOKS_URL", None)
    else:
        env["ERPCLAW_BOOKS_URL"] = books_url
    env["ERPCLAW_BOOKS_TOKEN"] = _dummy_books_entry()
    env["ERPCLAW_TODAY"] = "2026-11-15"
    env["TZ"] = "UTC"
    port = _free_port()
    proc = subprocess.Popen(
        [chat_path, "serve", "--port", str(port)],
        env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    drain = _Drain(proc)
    drain.start()
    base_url = None
    deadline = time.monotonic() + SERVE_START_TIMEOUT
    while time.monotonic() < deadline and proc.poll() is None:
        text = drain.text()
        match = re.search(r"server listening on (\S+)", text)
        if match:
            base_url = match.group(1).rstrip("/")
            break
        time.sleep(0.1)
    if base_url is None:
        output = drain.text()
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        pytest.fail(f"serve did not start: {output[-2000:] or 'no output'}")
    return proc, drain, base_url, port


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


def _request(method: str, url: str, body=None, headers: dict | None = None):
    """One request with no proxy; returns (status, headers, bytes)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None
    shown = dict(headers or {})
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        shown.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=data, headers=shown, method=method)
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.headers, response.read(300000)
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read(300000)
        except Exception:
            payload = b""
        return exc.code, exc.headers, payload


EVIL_ACAO = "https://evil.example.invalid"
MISSING_CARD = "no-such-card-here"
TOKEN_CARD = "Ab3-definitely-a-made-up-card-token-for-t471-only-9"


class _StubBooks(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _StubBooksHandler)
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def record(self, entry: dict) -> None:
        with self._lock:
            self.calls.append(entry)

    def count(self) -> int:
        with self._lock:
            return len(self.calls)


class _StubBooksHandler(BaseHTTPRequestHandler):
    server: _StubBooks

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        lowered = {name.lower(): value for name, value in self.headers.items()}
        self.server.record({"method": self.command, "path": self.path,
                            "headers": lowered, "body": body})
        raw_path = self.path.split("?", 1)[0]
        if raw_path == f"/api/cards/{MISSING_CARD}":
            self._send(404, "text/plain", b"Not found", extra=False)
        elif raw_path == "/api/waiting" and "redirect=1" in self.path:
            self.send_response(302)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "0")
            self.send_header("Location", "/waiting")
            self.end_headers()
        else:
            payload = json.dumps({"ok": True, "method": self.command,
                                  "path": self.path}).encode()
            self._send(200, "application/json", payload, extra=True)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle
    do_PATCH = _handle

    def _send(self, code: int, content_type: str, body: bytes, extra: bool) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra:
            # What the proxy must not pass back, and what it must.
            self.send_header("Access-Control-Allow-Origin", EVIL_ACAO)
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Set-Cookie", "stub-first=1; Path=/; HttpOnly")
            self.send_header("Set-Cookie", "stub-second=2; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    """Serve pointed at the stub books server, with its output drain."""
    chat_path = _resolve_chat_binary()
    trial_dir = str(tmp_path_factory.mktemp("proxy-trial"))

    server = _StubBooks()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        books_url = f"http://127.0.0.1:{server.server_address[1]}"
        proc, drain, base_url, port = _start_serve(chat_path, trial_dir, MADE_UP, books_url)
        try:
            yield {"base": base_url, "port": port, "stub": server, "drain": drain}
        finally:
            _stop(proc)
    finally:
        server.shutdown()
        server.server_close()


ALLOW_CASES = [
    ("POST", "/api/sign-in", {"name": "owner", "code": "000000"}),
    ("POST", "/api/sign-out", {}),
    ("GET", "/api/me", None),
    ("GET", "/api/waiting", None),
    ("GET", f"/api/cards/{TOKEN_CARD}", None),
    ("POST", f"/api/cards/{TOKEN_CARD}/yes", {"version": 1}),
    ("POST", f"/api/cards/{TOKEN_CARD}/no", {"version": 1}),
    ("POST", f"/api/cards/{TOKEN_CARD}/change", {"note": "make it 3", "version": 1}),
]


def test_allowed_routes_pass_to_the_fixed_target(served):
    for method, rest, body in ALLOW_CASES:
        before = served["stub"].count()
        status, _, payload = _request(method, served["base"] + "/books" + rest, body)
        assert status == 200, f"{method} /books{rest} gave {status}: {payload[:200]!r}"
        assert served["stub"].count() == before + 1
        seen = served["stub"].calls[-1]
        assert seen["method"] == method
        assert seen["path"] == rest, seen
        echoed = json.loads(payload.decode())
        assert echoed["path"] == rest, echoed


def test_query_passes_with_the_path(served):
    before = served["stub"].count()
    status, _, payload = _request("GET", served["base"] + "/books/api/me?x=1&y=2")
    assert status == 200
    assert served["stub"].count() == before + 1
    assert served["stub"].calls[-1]["path"] == "/api/me?x=1&y=2"


def test_refused_paths_make_no_request(served):
    cases = [
        ("POST", "/books/mcp", 404),
        ("GET", "/books/mcp", 404),
        ("GET", f"/books/a/{TOKEN_CARD}", 404),
        ("GET", "/books/waiting", 404),
        ("GET", "/books/sign-in", 404),
        ("GET", "/books/api/anything-else", 404),
        ("GET", "/books/api/cards", 404),
        ("GET", f"/books/api/cards/{TOKEN_CARD}/maybe", 404),
        ("POST", "/books/../mcp", 404),
        ("POST", "/books/%2e%2e/mcp", 404),
        ("POST", "/books/%2E%2E/mcp", 404),
        ("GET", "/books/api%2fme", 404),
        ("GET", "/books//api/me", 404),
        ("GET", "/books/api/me/", 404),
        ("GET", "/books", 404),
        ("GET", "/books/", 404),
    ]
    for method, path, want in cases:
        before = served["stub"].count()
        status, _, _ = _request(method, served["base"] + path)
        assert status == want, f"{method} {path} gave {status}"
        assert served["stub"].count() == before, f"{method} {path} reached the books server"


def test_known_route_with_another_method_answers_405(served):
    cases = [
        ("GET", "/books/api/sign-in", "POST"),
        ("GET", "/books/api/sign-out", "POST"),
        ("POST", "/books/api/me", "GET"),
        ("POST", "/books/api/waiting", "GET"),
        ("POST", f"/books/api/cards/{TOKEN_CARD}", "GET"),
        ("GET", f"/books/api/cards/{TOKEN_CARD}/yes", "POST"),
        ("PUT", f"/books/api/cards/{TOKEN_CARD}/no", "POST"),
        ("DELETE", "/books/api/me", "GET"),
    ]
    for method, path, allow in cases:
        before = served["stub"].count()
        status, headers, _ = _request(method, served["base"] + path)
        assert status == 405, f"{method} {path} gave {status}"
        assert headers.get("Allow") == allow, f"{method} {path}: Allow={headers.get('Allow')!r}"
        assert served["stub"].count() == before, f"{method} {path} reached the books server"


def test_forwarded_headers_chat_auth_and_chat_cookie_are_dropped(served):
    chat = "Basic " + base64.b64encode(f"opencode:{MADE_UP}".encode()).decode()
    headers = {
        "Forwarded": "for=203.0.113.7",
        "X-Forwarded-For": "203.0.113.7",
        "X-Forwarded-Host": "evil.example.invalid",
        "X-Forwarded-Proto": "https",
        "X-Real-IP": "203.0.113.7",
        "Authorization": chat,
        "Cookie": f"opencode_session_{served['port']}=chat-secret; "
                  f"opencode_session=chat-secret; erpclaw_session=books-secret; "
                  "erpclaw_csrf=csrf-secret",
        "X-CSRF": "csrf-secret",
    }
    before = served["stub"].count()
    status, _, _ = _request("GET", served["base"] + "/books/api/me", headers=headers)
    assert status == 200
    assert served["stub"].count() == before + 1
    seen = served["stub"].calls[-1]["headers"]
    for name in ("forwarded", "x-forwarded-for", "x-forwarded-host",
                 "x-forwarded-proto", "x-real-ip", "authorization"):
        assert name not in seen, f"{name} reached the books server: {seen}"
    assert seen.get("x-csrf") == "csrf-secret", seen
    assert seen.get("cookie") == "erpclaw_session=books-secret; erpclaw_csrf=csrf-secret", seen
    # No forwarded header is added either.
    assert not [name for name in seen if name == "forwarded" or name.startswith("x-forwarded-")
                or name == "x-real-ip"]


def test_books_answer_passes_back_without_access_control_headers(served):
    status, headers, payload = _request("GET", served["base"] + "/books/api/me")
    assert status == 200
    assert EVIL_ACAO not in str(headers), str(headers)
    assert headers.get("Access-Control-Allow-Origin") is None, str(headers)
    assert headers.get("Access-Control-Allow-Credentials") is None, str(headers)
    cookies = headers.get_all("Set-Cookie") or []
    assert len(cookies) == 2, cookies
    assert json.loads(payload.decode())["ok"] is True


def test_redirect_passes_without_being_followed(served):
    import http.client

    before = served["stub"].count()
    # http.client follows nothing, unlike urllib.
    host, _, port = served["base"].partition("://")[2].partition(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=30)
    conn.request("GET", "/books/api/waiting?redirect=1")
    response = conn.getresponse()
    status = response.status
    location = response.getheader("Location")
    response.read()
    conn.close()
    assert status == 302, status
    assert location == "/waiting", location
    assert served["stub"].count() == before + 1


def test_books_error_passes_with_its_status(served):
    status, _, payload = _request("GET", served["base"] + f"/books/api/cards/{MISSING_CARD}")
    assert status == 404, status
    assert payload == b"Not found"


def test_no_log_line_holds_a_token(served):
    fresh = "Zz9-fresh-made-up-token-for-the-t471-leak-check-8"
    _request("GET", served["base"] + f"/books/api/cards/{fresh}")
    _request("GET", served["base"] + f"/books/api/cards/{MISSING_CARD}")
    _request("GET", served["base"] + f"/books/api/cards/{fresh}/bogus")
    _request("GET", served["base"] + f"/books/api/cards/{fresh}/yes")
    time.sleep(1)
    output = served["drain"].text()
    assert TOKEN_CARD not in output
    assert MISSING_CARD not in output
    assert fresh not in output
    assert "[redacted]" in output, output[-2000:]


def test_chat_api_still_needs_its_password(served):
    status, _, _ = _request("GET", served["base"] + "/api/info")
    assert status == 401, status
    chat = "Basic " + base64.b64encode(f"opencode:{MADE_UP}".encode()).decode()
    status, _, payload = _request("GET", served["base"] + "/api/info",
                                  headers={"Authorization": chat})
    assert status == 200, status
    assert json.loads(payload.decode()).get("version")


def test_no_setting_answers_503(tmp_path):
    chat_path = _resolve_chat_binary()
    proc, drain, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP, None)
    try:
        for path in ("/books/api/me", f"/books/api/cards/{TOKEN_CARD}",
                     "/books/mcp", "/books/api/anything-else"):
            status, _, payload = _request("GET", base_url + path)
            assert status == 503, f"GET {path} gave {status}"
            assert payload.decode() == "the books address is not set"
        status, _, payload = _request("POST", base_url + "/books/api/sign-in", {"name": "x"})
        assert status == 503, status
        assert payload.decode() == "the books address is not set"
    finally:
        _stop(proc)


def test_non_loopback_setting_stops_serve(tmp_path):
    chat_path = _resolve_chat_binary()
    trial_dir = str(tmp_path / "trial")
    env = _no_proxy_env(S.trial_env(trial_dir))
    work = os.path.join(trial_dir, "work")
    cfg = S.render(books_url="http://127.0.0.1:9/", model="mock/mock-small",
                   mock_url="http://127.0.0.1:9/")
    with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    env["OPENCODE_PASSWORD"] = MADE_UP
    env["ERPCLAW_BOOKS_URL"] = "http://books.example.invalid:8101"
    env["ERPCLAW_BOOKS_TOKEN"] = _dummy_books_entry()
    env["ERPCLAW_TODAY"] = "2026-11-15"
    env["TZ"] = "UTC"
    proc = subprocess.Popen(
        [chat_path, "serve", "--port", str(_free_port())],
        env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    drain = _Drain(proc)
    drain.start()
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and proc.poll() is None:
            if "server listening on" in drain.text():
                pytest.fail("serve started with a non-loopback books address")
            time.sleep(0.2)
        assert proc.poll() is not None, "serve neither started nor stopped"
        output = drain.text()
        assert "loopback" in output.lower(), output[-2000:]
        assert "server listening on" not in output
    finally:
        _stop(proc)


# ---------------------------------------------------------------------------
# Live: serve with a real books server on made-up books
# ---------------------------------------------------------------------------

INVOICE = {"customer": "Acme Corporation",
           "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _test_db_url() -> str:
    url = os.environ.get("ERPCLAW_PG_TEST_URL")
    assert url, "ERPCLAW_PG_TEST_URL is not set"
    return url


def _wait_for_books_health(public_url: str, timeout: float = 60) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status, _, payload = _request("GET", public_url + "/health")
        except OSError:
            time.sleep(0.5)
            continue
        if status == 200:
            try:
                data = json.loads(payload.decode())
            except ValueError:
                data = None
            if isinstance(data, dict) and data.get("ok") is True:
                return True
        time.sleep(0.5)
    return False


def _start_books(open_page: bool):
    """Start the books server on the trial database, like chatcheck does."""
    binary = shutil.which("erpclaw-books-server")
    if not binary:
        pytest.skip("erpclaw-books-server is not on PATH")
    last_error = "unknown"
    for _ in range(3):
        port = _free_port()
        public_url = f"http://127.0.0.1:{port}"
        run_env = dict(os.environ)
        run_env["ERPCLAW_DATABASE_URL"] = _test_db_url()
        run_env["ERPCLAW_ALLOW_OWNER_RUNTIME"] = "1"
        run_env["ERPCLAW_BOOKS_LISTEN"] = f"127.0.0.1:{port}"
        run_env["ERPCLAW_BOOKS_PUBLIC_URL"] = public_url
        run_env["TZ"] = "UTC"
        if open_page:
            run_env["ERPCLAW_BOOKS_OPEN_PAGE"] = "1"
        else:
            run_env.pop("ERPCLAW_BOOKS_OPEN_PAGE", None)
        proc = subprocess.Popen(
            [binary], env=run_env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1)
        drain = _Drain(proc)
        drain.start()
        if _wait_for_books_health(public_url):
            return proc, drain, public_url
        last_error = drain.text()[-2000:]
        _stop(proc)
        time.sleep(1)
    pytest.fail(f"the books server did not start: {last_error}")


def _prepare_card(engine) -> None:
    """One waiting invoice card by the owner, through the door only."""
    from erpclaw_core import door

    owner = door.person(engine)
    result = door.act(engine, "create_invoice", dict(INVOICE), owner,
                      conversation_id=str(uuid.uuid4()))
    assert result.get("kind") == "card", result


def _mint_owner_code(engine) -> str:
    from erpclaw_core import administration

    with engine.begin() as conn:
        return administration.mint_sign_in_code(conn, "owner", "owner")


def _cookies_of(headers) -> dict:
    found: dict = {}
    for raw in headers.get_all("Set-Cookie") or []:
        pair = raw.split(";", 1)[0]
        name, _, value = pair.partition("=")
        if name.strip():
            found[name.strip()] = value.strip()
    return found


def _cookie_header(cookies: dict) -> dict:
    return {"Cookie": "; ".join(f"{name}={value}" for name, value in cookies.items())}


def _waiting_token(payload: bytes) -> str:
    data = json.loads(payload.decode())
    assert isinstance(data, dict), data
    mine = data.get("mine") or []
    assert mine, f"the waiting list holds no own card: {data}"
    link = mine[0].get("link")
    assert isinstance(link, str) and link.startswith("/a/"), mine[0]
    return link.rsplit("/", 1)[-1]


def test_signed_in_books_through_the_one_origin(engine, tmp_path):
    """Sign in, fetch a card and the waiting list, all through ``serve``.

    No chat password is sent: the chat server's own sign-in does not guard
    ``/books/...``. The books server's loopback guard sees a loopback Host
    and no forwarded header on each request.
    """
    _resolve_chat_binary()
    _prepare_card(engine)
    code = _mint_owner_code(engine)
    books_proc, _, books_url = _start_books(open_page=False)
    try:
        chat_path = _resolve_chat_binary()
        proc, drain, base_url, _ = _start_serve(chat_path, str(tmp_path / "trial"),
                                               MADE_UP, books_url)
        try:
            status, headers, payload = _request(
                "POST", base_url + "/books/api/sign-in",
                {"name": "owner", "code": code})
            assert status == 200, f"sign-in gave {status}: {payload[:300]!r}"
            assert json.loads(payload.decode()).get("name") == "owner"
            cookies = _cookies_of(headers)
            assert "erpclaw_session" in cookies and "erpclaw_csrf" in cookies, cookies

            status, _, payload = _request("GET", base_url + "/books/api/me",
                                          headers=_cookie_header(cookies))
            assert status == 200, payload[:300]
            assert json.loads(payload.decode()) == {"name": "owner"}

            status, _, payload = _request("GET", base_url + "/books/api/waiting",
                                          headers=_cookie_header(cookies))
            assert status == 200, payload[:300]
            token = _waiting_token(payload)

            status, _, payload = _request("GET", base_url + f"/books/api/cards/{token}",
                                          headers=_cookie_header(cookies))
            assert status == 200, payload[:300]
            card = json.loads(payload.decode())
            assert card["state"] == "waits", card
            assert card["action"] == "create_invoice", card

            # The chat side's own API stays guarded while the books routes pass.
            status, _, _ = _request("GET", base_url + "/api/info")
            assert status == 401, status

            time.sleep(1)
            assert token not in drain.text()
        finally:
            _stop(proc)
    finally:
        _stop(books_proc)


def test_open_books_through_the_one_origin(engine, tmp_path):
    """The same reads in the books server's open mode, through ``serve``.

    Each request carries the open-mode token cookie; the loopback guard
    accepts them (200, not 403).
    """
    from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE, open_token_for_url

    _resolve_chat_binary()
    _prepare_card(engine)
    books_proc, _, books_url = _start_books(open_page=True)
    try:
        open_token = open_token_for_url(books_url)
        assert open_token, "the open-mode token file is missing"
        jar = {OPEN_TOKEN_COOKIE: open_token}
        chat_path = _resolve_chat_binary()
        proc, drain, base_url, _ = _start_serve(chat_path, str(tmp_path / "trial"),
                                               MADE_UP, books_url)
        try:
            # Without the token cookie the gate still refuses, through the proxy.
            status, _, payload = _request("GET", base_url + "/books/api/waiting")
            assert status == 403, f"{status}: {payload[:200]!r}"
            assert json.loads(payload.decode()).get("error") == "open_token_needed"

            status, _, payload = _request("GET", base_url + "/books/api/waiting",
                                          headers=_cookie_header(jar))
            assert status == 200, f"the guard refused: {status} {payload[:300]!r}"
            token = _waiting_token(payload)

            status, _, payload = _request("GET", base_url + f"/books/api/cards/{token}",
                                          headers=_cookie_header(jar))
            assert status == 200, f"the guard refused: {status} {payload[:300]!r}"
            card = json.loads(payload.decode())
            assert card["state"] == "waits", card
            assert card["action"] == "create_invoice", card

            time.sleep(1)
            assert token not in drain.text()
            assert open_token not in drain.text()
        finally:
            _stop(proc)
    finally:
        _stop(books_proc)
