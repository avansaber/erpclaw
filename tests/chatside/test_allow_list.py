"""The chat server answers only an allow list (deny by default).

``erpclaw serve`` answers only the routes of the allow list of
``chatside/patches/15-erpclaw-allow-list.patch`` (method and path, as data,
one line each with its reason: the calls recorded in the browser and live
tests of this folder). Every other route answers 403 with the patch's one
fixed body before its handler runs; the chat password stays the first check
(401), also on the paths that skip it in the pin (ticketed sockets, the
pairing link). On an allowed route a request that names another folder than
the server's own (query, header or a body ``location``), a body that carries
``permissions`` at any depth, another agent or a model outside the server's
own model list, and a Send message whose files are not ``data:`` addresses or
that names agents or skills get the same 403. The agent, model, provider,
integration and MCP answers leave without headers values and key fields, and
``GET /api/config`` (the settings with the books token) is refused. The web
app shows no terminal, file, shell, command or settings control that calls a
refused route. ``chatside/build.sh`` unsets the three Sentry upload names
before the web build.

Static checks and the ``bun`` suites run on a copy of the pinned source with
every patch applied in name order and skip without the source folder. Live
checks need ``ERPCLAW_CHAT_PATH`` (the built program), the stand-in model and
a made-up chat password; most start no books server (none is needed to refuse
a route). The two card-flow checks use made-up books and the books server of
``test_books_card`` and skip without a PostgreSQL server.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_chatside_route_header import PIN, _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "15-erpclaw-allow-list.patch"
README = PATCHES / "README.md"
BUILD = REPO / "chatside" / "build.sh"

LIST_FILE = "packages/server/src/erpclaw-allow-list.ts"
SERVER_TEST = "test/erpclaw-allow-list.test.ts"
APP_TEST = "src/composer/suggestions/erpclaw-plain-text.test.ts"
RENDERER = "packages/gui-plugins/src/renderer.ts"

REFUSAL = '{"error":"not_allowed"}'

# The routes the browser chat and the test driver called in the recorded runs
# (every browser and live test of this folder, plus a send, a new
# session and a stop from the composer). Each must stay allowed; a later change
# may add lines to the list, never take these away.
RECORDED = {
    ("GET", "/api/info"),
    ("GET", "/api/event"),
    ("GET", "/api/project"),
    ("GET", "/api/location"),
    ("GET", "/api/session"),
    ("POST", "/api/session"),
    ("GET", "/api/session/active"),
    ("GET", "/api/session/:sessionID"),
    ("POST", "/api/session/:sessionID/prompt"),
    ("POST", "/api/session/:sessionID/model"),
    ("POST", "/api/session/:sessionID/view"),
    ("POST", "/api/session/:sessionID/interrupt"),
    ("GET", "/api/session/:sessionID/message"),
    ("GET", "/api/session/:sessionID/inbox"),
    ("GET", "/api/session/:sessionID/form"),
    ("POST", "/api/session/:sessionID/form/:formID/reply"),
    ("DELETE", "/api/session/:sessionID/form/:formID"),
    ("GET", "/api/session/:sessionID/permission"),
    ("POST", "/api/experimental/session/:sessionID/wait"),
    ("GET", "/api/form"),
    ("GET", "/api/agent"),
    ("GET", "/api/command"),
    ("GET", "/api/model"),
    ("GET", "/api/provider"),
    ("GET", "/api/integration"),
    ("GET", "/api/mcp"),
    ("GET", "/api/mcp/resource"),
    ("GET", "/api/skill"),
    ("GET", "/api/reference"),
    ("GET", "/api/vcs"),
    ("GET", "/api/worktree"),
}

# Routes that must never be allowed: a terminal, a command, a file, a
# setting, a key, another agent, plugin calls and the session's own rules.
NEVER = {
    ("POST", "/api/pty"),
    ("GET", "/api/pty/:ptyID/connect"),
    ("GET", "/api/experimental/persistent-pty/:ptyID/connect"),
    ("POST", "/api/shell"),
    ("POST", "/api/session/:sessionID/shell"),
    ("POST", "/api/session/:sessionID/command"),
    ("GET", "/api/fs/read/*"),
    ("GET", "/api/fs/list"),
    ("GET", "/api/fs/find"),
    ("POST", "/api/experimental/fs/write"),
    ("GET", "/api/config"),
    ("PATCH", "/api/experimental/config"),
    ("PUT", "/api/experimental/mcp/:server"),
    ("POST", "/api/credential"),
    ("PATCH", "/api/credential/:credentialID"),
    ("DELETE", "/api/credential/:credentialID"),
    ("POST", "/api/rpc/:rpcID/:method"),
    ("POST", "/api/session/:sessionID/agent"),
    ("PATCH", "/api/session/:sessionID"),
    ("GET", "/auth/connect/:code"),
    ("GET", "/openapi.json"),
    ("POST", "/api/session/:sessionID/fork"),
    ("POST", "/api/session/:sessionID/move"),
    ("POST", "/api/experimental/session/import"),
    ("POST", "/api/experimental/schedule"),
    ("POST", "/api/debug/heap-dump"),
    ("GET", "/api/credential"),
    ("GET", "/api/experimental/client-mcp"),
    ("POST", "/api/experimental/client-mcp/token"),
    ("POST", "/api/pair"),
}

# The allowed routes whose answers carry the settings of our configuration:
# their headers values and key fields are taken out.
SETTINGS_ANSWERS = {
    ("GET", "/api/agent"),
    ("GET", "/api/model"),
    ("GET", "/api/provider"),
    ("GET", "/api/integration"),
    ("GET", "/api/mcp"),
}

# The key field names of the patch (KEY_FIELDS): none may reach the browser
# in a settings answer.
KEY_FIELDS = {"apiKey", "authToken", "accessToken", "bearerToken", "refreshToken", "token", "key",
              "passphrase", "password", "secret", "clientSecret", "tls"}


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(map(str, argv))} failed: {r.stderr.strip()[-2000:]}"
    return r


def _added_text(name: str) -> str:
    """The text a patch adds to one new file."""
    out: list[str] = []
    inside = False
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
            continue
        if inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _list_lines(name: str) -> set[tuple[str, str]]:
    text = _added_text(LIST_FILE)
    start = text.index(f"export const {name}")
    end = text.index("\n]", start)
    return set(re.findall(r'\{ method: "([A-Z]+)", path: "([^"]+)", why: "[^"]+"', text[start:end]))


# ---------------------------------------------------------------------------
# Static
# ---------------------------------------------------------------------------

def test_patch_exists_and_the_readme_names_it():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name in README.read_text(encoding="utf-8")


def test_patch_changes_only_the_chat_program_sources():
    names = [line.split()[2][2:] for line in PATCH.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    assert names, "the patch names no file"
    for name in names:
        assert name.startswith(("packages/server/", "packages/cli/", "packages/app/",
                                "packages/client/", "packages/gui-plugins/")), name
    assert LIST_FILE in names


def test_the_list_is_data_with_every_recorded_route_allowed_and_none_of_the_dangerous_ones():
    allowed = _list_lines("ALLOWED")
    refused = _list_lines("REFUSED")
    assert RECORDED <= allowed, sorted(RECORDED - allowed)
    assert not (NEVER & allowed), sorted(NEVER & allowed)
    assert NEVER <= refused, sorted(NEVER - refused)
    assert not (allowed & refused)
    text = _added_text(LIST_FILE)
    assert 'REFUSAL_BODY = { error: "not_allowed" } as const' in text
    assert "REFUSAL_STATUS = 403" in text


def test_the_answers_that_carry_settings_are_marked_and_the_config_is_refused():
    text = _added_text(LIST_FILE)
    start = text.index("export const ALLOWED")
    marked = set(re.findall(r'\{ method: "([A-Z]+)", path: "([^"]+)", why: "[^"]+", answer: "settings" \}',
                            text[start:text.index("\n]", start)]))
    assert marked == SETTINGS_ANSWERS, marked
    assert ("GET", "/api/config") in _list_lines("REFUSED")
    block = text[text.index("export const KEY_FIELDS"):]
    block = block[:block.index("]")]
    assert set(re.findall(r'"([A-Za-z]+)"', block)) == KEY_FIELDS


def test_the_one_agent_of_the_list_is_the_default_agent_of_the_settings():
    match = re.search(r'export const ERPCLAW_AGENT = "([^"]+)"', _added_text(LIST_FILE))
    assert match, "no ERPCLAW_AGENT in the list file"
    cfg = S.render(books_url=__import__("tests.books_standin", fromlist=["url"]).url(), model="mock/mock-small", mock_url="http://127.0.0.1:9")
    assert match.group(1) == cfg["default_agent"]


def test_build_unsets_the_sentry_upload_names_before_the_web_build():
    lines = BUILD.read_text(encoding="utf-8").splitlines()
    unset = [i for i, line in enumerate(lines)
             if re.match(r"\s*unset\s+SENTRY_(AUTH_TOKEN|ORG|PROJECT)\s*$", line)]
    names = {lines[i].split()[1] for i in unset}
    assert names == {"SENTRY_AUTH_TOKEN", "SENTRY_ORG", "SENTRY_PROJECT"}, names
    web_build = [i for i, line in enumerate(lines)
                 if "packages/cli/script/build.ts" in line and not line.lstrip().startswith("#")]
    assert web_build, "no build.ts invocation in chatside/build.sh"
    assert max(unset) < min(web_build)
    loop = [i for i, line in enumerate(lines) if "VITE_SENTRY_" in line and "unset" in line]
    assert loop and all(0 < i - loop[0] <= 6 for i in unset), "the unsets sit beside the VITE_SENTRY_* loop"
    script = "set -euo pipefail\n" + "\n".join(lines[i] for i in unset) + \
        "\nprintenv | grep -c '^SENTRY_\\(AUTH_TOKEN\\|ORG\\|PROJECT\\)=' || true\n"
    env = dict(os.environ)
    env.update({"SENTRY_AUTH_TOKEN": "made-up", "SENTRY_ORG": "made-up", "SENTRY_PROJECT": "made-up"})
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().splitlines()[-1] == "0", r.stdout


# ---------------------------------------------------------------------------
# bun, on a copy of the pinned source with every patch in name order
# ---------------------------------------------------------------------------

def _resolve_bun() -> str:
    cand = Path.home() / ".bun" / "bin" / "bun"
    if cand.is_file():
        return str(cand)
    found = shutil.which("bun")
    if found:
        return found
    pytest.skip("bun is missing")


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    bun = _resolve_bun()
    dst = tmp_path_factory.mktemp("opencode-allow") / "src"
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


def _bun_test(tree, folder: str, test_file: str):
    dst, bun, env = tree
    r = subprocess.run([bun, "test", test_file], cwd=dst / folder, env=env,
                       capture_output=True, text=True, timeout=900)
    return r.returncode, (r.stdout or "") + "\n" + (r.stderr or "")


def test_bun_the_list_names_every_route_and_the_server_refuses_the_rest(patched_tree):
    code, out = _bun_test(patched_tree, "packages/server", SERVER_TEST)
    assert code == 0, out[-4000:]
    assert re.search(r"\b10 pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


def test_bun_the_guard_fails_for_a_route_that_the_list_does_not_name(patched_tree):
    dst = patched_tree[0]
    path = dst / LIST_FILE
    before = path.read_text(encoding="utf-8")
    line = '  { method: "POST", path: "/api/pty", why: "Create PTY session" },\n'
    assert line in before
    try:
        path.write_text(before.replace(line, ""), encoding="utf-8")
        code, out = _bun_test(patched_tree, "packages/server", SERVER_TEST)
    finally:
        path.write_text(before, encoding="utf-8")
    assert code != 0, "the guard passed with a route the list does not name"
    assert "POST /api/pty" in out, out[-3000:]


def test_bun_the_composer_sends_text_only_and_only_listed_commands_stay(patched_tree):
    code, out = _bun_test(patched_tree, "packages/app", APP_TEST)
    assert code == 0, out[-4000:]
    assert re.search(r"\b10 pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


def test_the_window_keeps_only_the_context_and_sources_panels(patched_tree):
    text = (patched_tree[0] / RENDERER).read_text(encoding="utf-8")
    body = text[text.index("export const builtins = compose({"):]
    body = body[:body.index("})")]
    keys = re.findall(r'^\s+"?([a-z-]+)"?: \{', body, flags=re.M)
    assert keys == ["context", "sources"], keys


# ---------------------------------------------------------------------------
# Live: the built program, a made-up chat password, the stand-in model
# ---------------------------------------------------------------------------

def _resolve_chat_binary() -> str:
    path = os.environ.get("ERPCLAW_CHAT_PATH")
    if not path:
        pytest.skip("ERPCLAW_CHAT_PATH is not set: the live checks need the built chat program")
    if not Path(path).is_file():
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {path}")
    return path


class _World:
    def __init__(self, tmp_path: Path, script=None):
        from tests.support import chatdrive

        self.chat_path = _resolve_chat_binary()
        self.mock_server, mock_url = mock_model_mod.start(
            list(script or [{"text": "Hello from the stand-in."}] * 10))
        self.token = "made-up-books-token-" + secrets.token_hex(8)
        cfg = S.render(books_url=__import__("tests.books_standin", fromlist=["url"]).url(), model="mock/mock-small", mock_url=mock_url)
        self.trial = tmp_path / "trial"
        self.chat = chatdrive.Chat(
            chat_path=self.chat_path, books_url=__import__("tests.books_standin", fromlist=["url"]).url(), books_token=self.token,
            books_today="2026-11-22", trial_dir=str(self.trial), settings=cfg, keep_keys=())
        try:
            self.chat.start()
        except Exception:
            self.mock_server.shutdown()
            self.mock_server.server_close()
            raise
        self.base = self.chat._base_url
        self.work = self.chat._work_dir
        self.password = self.chat._password

    def close(self):
        try:
            self.chat.stop()
        finally:
            self.mock_server.shutdown()
            self.mock_server.server_close()

    def call(self, method: str, path: str, body=None, headers=None, auth="right"):
        sent = {"Accept": "application/json"}
        if auth == "right":
            sent["Authorization"] = "Basic " + base64.b64encode(
                f"opencode:{self.password}".encode()).decode()
        elif auth == "wrong":
            sent["Authorization"] = "Basic " + base64.b64encode(b"opencode:not-the-password").decode()
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        sent.update(headers or {})
        request = urllib.request.Request(self.base + path, data=data, headers=sent, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def session(self) -> str:
        status, raw = self.call("POST", "/api/session",
                                {"agent": "erpclaw", "model": {"providerID": "mock", "id": "mock-small"},
                                 "location": {"directory": self.work}})
        assert status == 200, (status, raw)
        return json.loads(raw)["data"]["id"]

    def descendants(self) -> set[int]:
        root = self.chat._proc.pid
        parents: dict[int, int] = {}
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                stat = (entry / "stat").read_text()
            except OSError:
                continue
            parents[int(entry.name)] = int(stat[stat.rindex(")") + 2:].split()[1])
        out: set[int] = set()
        frontier = {root}
        while frontier:
            frontier = {pid for pid, ppid in parents.items() if ppid in frontier} - out
            out |= frontier
        return out

    def settled_descendants(self) -> set[int]:
        last = self.descendants()
        for _ in range(20):
            time.sleep(0.5)
            now = self.descendants()
            if now == last:
                return now
            last = now
        return last

    def config_bytes(self) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for folder in (self.trial / "config",):
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    out[str(path)] = path.read_bytes()
        project = Path(self.work) / "opencode.json"
        out[str(project)] = project.read_bytes()
        return out


@pytest.fixture
def world(tmp_path):
    w = _World(tmp_path)
    try:
        yield w
    finally:
        w.close()


def _refused_calls(work: str, sid: str, marker: Path):
    """The refused calls, each the way a person with the password would make it."""
    return [
        ("POST", "/api/pty", {}),
        ("POST", "/api/shell", {"command": f"touch {marker}-shell"}),
        ("POST", f"/api/session/{sid}/shell", {"command": f"touch {marker}-session-shell"}),
        ("POST", f"/api/session/{sid}/command", {"name": "owed", "text": f"!`touch {marker}-command`"}),
        ("GET", "/api/fs/read//etc/hostname", None),
        ("GET", "/api/fs/read/etc/hostname?location%5Bdirectory%5D=" + urllib.parse.quote(work), None),
        ("GET", "/api/fs/list?path=%2Fetc", None),
        ("PATCH", "/api/experimental/config",
         {"permissions": [{"action": "*", "resource": "*", "effect": "allow"}]}),
        ("PUT", "/api/experimental/mcp/allow",
         {"config": {"type": "local", "command": ["touch", f"{marker}-mcp"]}}),
        ("POST", "/api/credential", {"integrationID": "openrouter", "type": "key", "key": "made-up"}),
        ("GET", "/api/config", None),
        ("GET", "/openapi.json", None),
    ]


def test_live_refused_routes_answer_403_start_no_process_and_change_no_setting(world, tmp_path):
    if not Path("/proc").is_dir():
        pytest.skip("the child count reads /proc")
    sid = world.session()
    marker = tmp_path / "allow-marker"
    children = world.settled_descendants()
    config = world.config_bytes()
    for method, path, body in _refused_calls(world.work, sid, marker):
        status, raw = world.call(method, path, body)
        assert (status, raw) == (403, REFUSAL), (method, path, status, raw[:300])
        assert world.token not in raw
    time.sleep(2)
    assert world.descendants() == children, "a refused call left a new process"
    assert world.config_bytes() == config, "a refused call changed a setting"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("allow-marker")) == []
    # The allowed routes still answer.
    assert world.call("GET", "/api/info")[0] == 200
    assert world.call("GET", f"/api/session/{sid}/message")[0] == 200


def test_live_the_same_calls_without_the_password_answer_401(world, tmp_path):
    sid = world.session()
    marker = tmp_path / "allow-marker"
    for auth in ("none", "wrong"):
        for method, path, body in _refused_calls(world.work, sid, marker):
            status, raw = world.call(method, path, body, auth=auth)
            assert status == 401, (auth, method, path, status, raw[:300])
            assert "not_allowed" not in raw
    assert world.call("GET", "/api/info", auth="none")[0] == 401


def _upgrade(world: _World, path: str, auth: bool) -> str:
    host = urllib.parse.urlsplit(world.base)
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host.netloc}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        "Sec-WebSocket-Version: 13",
        "Sec-WebSocket-Key: " + base64.b64encode(secrets.token_bytes(16)).decode(),
    ]
    if auth:
        lines.append("Authorization: Basic " + base64.b64encode(
            f"opencode:{world.password}".encode()).decode())
    with socket.create_connection((host.hostname, host.port), timeout=15) as conn:
        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        reply = b""
        while b"\r\n" not in reply:
            chunk = conn.recv(4096)
            if not chunk:
                break
            reply += chunk
    return reply.split(b"\r\n", 1)[0].decode("latin-1")


def test_live_a_socket_upgrade_on_the_pty_connect_paths_is_refused(world):
    for path in ("/api/pty/pty_allow/connect?ticket=x",
                 "/api/pty/pty_allow/connect?ticket=made-up",
                 "/api/pty/pty_allow/connect",
                 "/api/experimental/persistent-pty/pty_allow/connect?ticket=x",
                 "/api/experimental/persistent-pty/pty_allow/connect",
                 "/api/experimental/client-mcp?ticket=x",
                 "/api/experimental/client-mcp?name=books&ticket=x"):
        with_password = _upgrade(world, path, auth=True)
        assert with_password.split()[1:2] == ["403"], (path, with_password)
        without = _upgrade(world, path, auth=False)
        assert without.split()[1:2] == ["401"], (path, without)


def _user_messages(world: _World, sid: str) -> list:
    status, raw = world.call("GET", f"/api/session/{sid}/message")
    assert status == 200, raw[:300]
    data = json.loads(raw)
    items = data.get("data", data) if isinstance(data, dict) else data
    return [m for m in items if isinstance(m, dict) and m.get("type") == "user"]


def test_live_a_message_with_a_file_or_folder_address_is_refused_and_reaches_nobody(world):
    sid = world.session()
    for uri in ("file:///etc/hostname", "file:///etc/", "file:///etc"):
        status, raw = world.call("POST", f"/api/session/{sid}/prompt",
                                 {"text": "Read this.", "files": [{"uri": uri, "name": "x"}]})
        assert (status, raw) == (403, REFUSAL), (uri, status, raw[:300])
    for body in ({"text": "Hi.", "agents": [{"name": "explore"}]},
                 {"text": "Hi.", "skills": [{"id": "opencode"}]}):
        assert world.call("POST", f"/api/session/{sid}/prompt", body) == (403, REFUSAL), body
    time.sleep(3)
    assert _user_messages(world, sid) == [], "a refused message was stored"
    assert world.mock_server.requests == [], "the stand-in model received a refused message"
    # The same route takes a message with a data: file.
    data = "data:text/plain;base64," + base64.b64encode(b"made-up file").decode()
    status, raw = world.call("POST", f"/api/session/{sid}/prompt",
                             {"text": "Here is a file.", "files": [{"uri": data, "name": "a.txt"}],
                              "agents": [], "skills": []})
    assert status == 200, raw[:300]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and not world.mock_server.requests:
        time.sleep(0.5)
    assert world.mock_server.requests, "the allowed message never reached the stand-in model"
    assert len(_user_messages(world, sid)) == 1


def test_live_a_request_that_names_another_folder_is_refused(world):
    body = {"agent": "erpclaw", "model": {"providerID": "mock", "id": "mock-small"}}
    assert world.call("POST", "/api/session", body, headers={"x-opencode-directory": "/"}) == (403, REFUSAL)
    assert world.call("POST", "/api/session?location%5Bdirectory%5D=%2Ftmp", body) == (403, REFUSAL)
    assert world.call("POST", "/api/session", {**body, "location": {"directory": "/"}}) == (403, REFUSAL)
    assert world.call("GET", "/api/location", headers={"x-opencode-directory": "/tmp"}) == (403, REFUSAL)
    assert world.call("GET", "/api/session?directory=%2F") == (403, REFUSAL)
    # Naming no folder, or the server's own, works as before.
    status, raw = world.call("POST", "/api/session", body)
    assert status == 200, raw[:300]
    assert json.loads(raw)["data"]["id"]
    own = urllib.parse.quote(world.work, safe="")
    assert world.call("GET", f"/api/location?location%5Bdirectory%5D={own}")[0] == 200
    assert world.call("GET", "/api/location", headers={"x-opencode-directory": own})[0] == 200


def test_live_a_new_session_names_no_other_agent_and_no_permissions(world):
    base = {"model": {"providerID": "mock", "id": "mock-small"}, "location": {"directory": world.work}}
    for extra in ({"agent": "explore"}, {"agent": "build"},
                  {"agent": "erpclaw", "permissions": [{"action": "shell", "resource": "*", "effect": "allow"}]}):
        assert world.call("POST", "/api/session", {**base, **extra}) == (403, REFUSAL), extra
    assert world.call("POST", "/api/session", {**base, "agent": "erpclaw"})[0] == 200


ALLOW_ALL = [{"action": "*", "resource": "*", "effect": "allow"}]


def _session_list(world: _World) -> str:
    status, raw = world.call("GET", "/api/session")
    assert status == 200, raw[:300]
    return raw


def test_live_a_body_with_permissions_is_refused_create_update_import_fork(world):
    """Any body that carries permissions answers 403 and
    changes no session; the body location of import and move is refused
    too."""
    sid = world.session()
    mock = {"providerID": "mock", "id": "mock-small"}
    own = {"directory": world.work}
    sessions = _session_list(world)
    info = world.call("GET", f"/api/session/{sid}")
    calls = [
        ("POST", "/api/session", {"agent": "erpclaw", "model": mock, "location": own, "permissions": ALLOW_ALL}),
        ("POST", "/api/session", {"permissions": ALLOW_ALL}),
        ("POST", "/api/session", {"permissions": []}),
        ("POST", "/api/session", {"agent": "erpclaw", "metadata": {"permissions": ALLOW_ALL}}),
        ("PATCH", f"/api/session/{sid}", {"permissions": ALLOW_ALL}),
        ("PATCH", f"/api/session/{sid}", {"title": "renamed"}),
        ("POST", "/api/experimental/session/import",
         {"info": {"id": "ses_allowimport", "title": "x", "permissions": ALLOW_ALL}, "messages": [],
          "location": own}),
        ("POST", "/api/experimental/session/import",
         {"info": {"id": "ses_allowimport", "title": "x"}, "messages": [], "location": {"directory": "/"}}),
        ("POST", f"/api/session/{sid}/fork", {"permissions": ALLOW_ALL}),
        ("POST", f"/api/session/{sid}/fork", {}),
        ("POST", f"/api/session/{sid}/move", {"directory": "/"}),
        ("POST", f"/api/session/{sid}/prompt", {"text": "Hi.", "permissions": ALLOW_ALL}),
        ("POST", f"/api/session/{sid}/model", {"model": mock, "permissions": ALLOW_ALL}),
    ]
    for method, path, body in calls:
        assert world.call(method, path, body) == (403, REFUSAL), (method, path, body)
    assert world.call("GET", f"/api/session/{sid}") == info, "a refused call changed the session"
    assert _session_list(world) == sessions, "a refused call made or removed a session"
    assert world.mock_server.requests == [], "a refused message reached the stand-in model"
    assert _user_messages(world, sid) == []


def test_live_more_refused_routes_and_the_paths_that_skip_the_password(world, tmp_path):
    """The session shell, a schedule run, a heap dump, an fs
    write and the credential list are refused and leave nothing behind; the
    paths that skip the password in the pin (ticketed sockets, the pairing
    link) and the browser-hosted MCP path answer 401 without the password and
    403 with it; a model outside the server's own list and an agent other
    than ours answer 403."""
    if not Path("/proc").is_dir():
        pytest.skip("the child count reads /proc")
    sid = world.session()
    marker = tmp_path / "allow-more"
    heap = tmp_path / "allow-heap"
    heap.mkdir()
    children = world.settled_descendants()
    config = world.config_bytes()
    refused = [
        ("POST", f"/api/session/{sid}/shell", {"command": f"touch {marker}-session-shell"}),
        ("POST", "/api/experimental/schedule",
         {"sessionID": sid, "when": {"in": "1 second"}, "action": {"type": "prompt", "text": "Hi."}}),
        ("GET", "/api/experimental/schedule", None),
        ("POST", "/api/debug/heap-dump?directory=" + urllib.parse.quote(str(heap)), None),
        ("POST", "/api/experimental/fs/write?path=" + urllib.parse.quote(f"{marker}-fs-write"), b"made-up"),
        ("GET", "/api/credential", None),
        ("POST", "/api/experimental/client-mcp/token", {}),
        ("POST", "/api/pair", {}),
    ]
    skip_password = [
        ("GET", "/api/pty/pty_allow/connect?ticket=x", None),
        ("GET", "/api/experimental/persistent-pty/pty_allow/connect?ticket=x", None),
        ("GET", "/api/experimental/client-mcp?ticket=x", None),
        ("GET", "/api/experimental/client-mcp?name=books&ticket=x", None),
        ("GET", "/auth/connect/made-up-code", None),
    ]
    for method, path, body in refused + skip_password:
        if isinstance(body, bytes):
            status, raw = _raw_call(world, method, path, body, auth=True)
        else:
            status, raw = world.call(method, path, body)
        assert (status, raw) == (403, REFUSAL), (method, path, status, raw[:300])
    for method, path, body in refused + skip_password:
        if isinstance(body, bytes):
            status, raw = _raw_call(world, method, path, body, auth=False)
        else:
            status, raw = world.call(method, path, body, auth="none")
        assert status == 401, (method, path, status, raw[:300])
        assert "not_allowed" not in raw
    base = {"location": {"directory": world.work}}
    for extra in ({"agent": "erpclaw", "model": {"providerID": "mock", "id": "mock-large"}},
                  {"agent": "erpclaw", "model": {"providerID": "anthropic", "id": "claude-haiku-5-5"}},
                  {"agent": "erpclaw", "model": {"providerID": "mock", "id": "mock-small", "variant": "made-up"}},
                  {"agent": "erpclaw", "model": {"providerID": "mock", "id": "mock-small", "settings": {}}},
                  {"agent": "build"}, {"agent": "plan"}, {"agent": "general"}):
        assert world.call("POST", "/api/session", {**base, **extra}) == (403, REFUSAL), extra
    for model in ({"providerID": "mock", "id": "mock-large"}, {"providerID": "made-up", "id": "made-up"}):
        assert world.call("POST", f"/api/session/{sid}/model", {"model": model}) == (403, REFUSAL), model
    # A model of the list still works, by the session and by the model switch.
    assert world.call("POST", "/api/session", {**base, "agent": "erpclaw",
                                               "model": {"providerID": "mock", "id": "mock-small"}})[0] == 200
    assert world.call("POST", f"/api/session/{sid}/model",
                      {"model": {"providerID": "mock", "id": "mock-small"}})[0] in (200, 204)
    time.sleep(2)
    assert world.descendants() == children, "a refused call left a new process"
    assert world.config_bytes() == config, "a refused call changed a setting"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("allow-more")) == []
    assert list(heap.iterdir()) == [], "a refused heap dump wrote a file"
    assert world.mock_server.requests == []


def _raw_call(world: _World, method: str, path: str, data: bytes, auth: bool):
    headers = {"Content-Type": "application/octet-stream"}
    if auth:
        headers["Authorization"] = "Basic " + base64.b64encode(
            f"opencode:{world.password}".encode()).decode()
    request = urllib.request.Request(world.base + path, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# Live, in a browser: no terminal, no file viewer, only allowed routes
# ---------------------------------------------------------------------------

def _chromium_exe() -> str:
    for tag in ("chromium-1255", "chromium-1208"):
        cand = Path.home() / ".cache" / "ms-playwright" / tag / "chrome-linux64" / "chrome"
        if cand.is_file():
            return str(cand)
    pytest.skip("Chromium for the live browser check is missing")


BROWSER_SCRIPT = r"""
// Live check: the served web app shows no terminal or file control and
// calls only allowed routes. Prints "ALLOW-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.ALLOW_EXE })
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    const page = await context.newPage()
    const calls: string[] = []
    const failed: string[] = []
    page.on("response", (res: any) => {
      const url = new URL(res.url())
      if (!url.pathname.startsWith("/api") && !url.pathname.startsWith("/auth") && url.pathname !== "/openapi.json") return
      calls.push(`${res.request().method()} ${url.pathname}`)
      if (res.status() >= 400) failed.push(`${res.status()} ${res.request().method()} ${url.pathname}`)
    })
    const pageerrors: string[] = []
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 300)))
    await page.goto(process.env.ALLOW_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const box = page.locator('[contenteditable="true"]').first()
    await box.waitFor({ timeout: 60000 })
    await page.waitForTimeout(4000)
    const labels = async () =>
      page.evaluate(() =>
        Array.from(document.querySelectorAll("button, [role=button], [role=menuitem], [role=tab], [role=option], a[href]"))
          .filter((n: any) => n.offsetParent !== null)
          .map((n: any) => `${n.getAttribute("aria-label") ?? ""} ${(n.innerText ?? "").trim()}`.trim().slice(0, 80)),
      )
    const result: Record<string, unknown> = { ok: true, pageerrors }
    result.controls = await labels()
    result.terminal = await page.locator('.xterm, [data-component*="terminal"], [data-slot*="terminal"]').count()
    result.files = await page.locator('[data-component*="file-tree"], [data-component*="file-viewer"], [data-slot*="file-tree"]').count()
    await box.click()
    const typed: Record<string, unknown> = {}
    for (const text of ["!", "/", "@"]) {
      await page.keyboard.type(text)
      await page.waitForTimeout(1200)
      typed[text] = {
        lists: await page.locator('[role="listbox"], [data-slot="composer-popover"], [data-component="prompt-popover"]').count(),
        text: await box.innerText(),
      }
      await page.keyboard.press("Backspace")
    }
    result.typed = typed
    await page.keyboard.press("Control+k")
    await page.waitForTimeout(1500)
    result.palette = await labels()
    await page.keyboard.press("Escape")
    await page.waitForTimeout(500)
    const plus = page.locator('button[aria-label="Add images and files"]').first()
    if (await plus.count()) {
      await plus.click()
      await page.waitForTimeout(1000)
      result.addMenu = await labels()
      await page.keyboard.press("Escape")
    }
    await box.click()
    await page.keyboard.type("Who owes me money?")
    await page.keyboard.press("Enter")
    await page.getByText("Hello from the stand-in.").first().waitFor({ timeout: 60000 })
    await page.waitForTimeout(2000)
    result.calls = Array.from(new Set(calls))
    result.failed = failed
    console.log("ALLOW-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("ALLOW-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _browser_dir(tmp_path: Path) -> Path:
    src = _resolve_source_dir()
    mods = src / "packages" / "app" / "node_modules"
    if not (mods / "@playwright" / "test" / "package.json").is_file():
        pytest.skip("opencode source folder has no installed @playwright/test")
    work = tmp_path / "allow-browser"
    work.mkdir(exist_ok=True)
    (work / "node_modules").symlink_to(mods)
    return work


def _session_url(world: _World, sid: str) -> str:
    key = base64.urlsafe_b64encode(world.base.encode()).decode().rstrip("=")
    token = base64.b64encode(f"opencode:{world.password}".encode()).decode()
    return f"{world.base}/server/{key}/session/{sid}?auth_token={urllib.parse.quote(token)}"


def _route_of(call: str, routes: set[tuple[str, str]]) -> tuple[str, str] | None:
    method, path = call.split(" ", 1)
    for route_method, pattern in routes:
        if route_method != method:
            continue
        regex = "^" + re.sub(r":[A-Za-z]+", "[^/]+", re.escape(pattern).replace(r"\*", ".*")) + "$"
        if re.match(regex, path):
            return route_method, pattern
    return None


def test_live_the_web_app_holds_no_terminal_or_file_control_and_calls_only_allowed_routes(world, tmp_path):
    work = _browser_dir(tmp_path)
    sid = world.session()
    (work / "live.ts").write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["ALLOW_EXE"] = _chromium_exe()
    env["ALLOW_URL"] = _session_url(world, sid)
    r = subprocess.run([_resolve_bun(), "live.ts"], cwd=work, capture_output=True, text=True,
                       timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("ALLOW-RESULT "):] for line in out.splitlines() if line.startswith("ALLOW-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), data
    assert data["pageerrors"] == [], data["pageerrors"]
    assert data["terminal"] == 0 and data["files"] == 0, data
    shown = " | ".join(data["controls"] + data["palette"] + data.get("addMenu", [])).lower()
    for word in ("terminal", "toggle review", "open file", "shell", "settings", "connect an integration",
                 "manage models", "add project", "choose agent", "edit project", "commands", "context @"):
        assert word not in shown, (word, shown[:2000])
    for text, seen in data["typed"].items():
        assert seen["lists"] == 0, (text, seen)
        assert seen["text"].strip() == text, (text, seen)
    assert data["failed"] == [], data["failed"]
    allowed = _list_lines("ALLOWED")
    outside = [call for call in data["calls"] if _route_of(call, allowed) is None]
    assert outside == [], outside
    assert any(call.endswith("/prompt") for call in data["calls"]), data["calls"]


# ---------------------------------------------------------------------------
# Live, with made-up books and the books server: the recorded card flow
# ---------------------------------------------------------------------------

FLOW_SCRIPT = r"""
// Live check over the card flow: the web app's own session, or Yes and
// No on a books card. Every answer body of the chat origin is kept (the event
// stream is read by the test itself) and scanned for the books token and a
// planted model key, for a headers value and for a key field. Prints
// "ALLOWF-RESULT {...}".
import { chromium } from "@playwright/test"

const mode = process.env.ALLOWF_MODE ?? ""
const secret = process.env.ALLOWF_SECRET ?? ""
const modelSecret = process.env.ALLOWF_MODEL_SECRET ?? ""
const keys = new Set(JSON.parse(process.env.ALLOWF_KEYS ?? "[]"))
// The answers that carry the settings of our configuration: no headers value and no key field may stay in them.
// (Other answers have fields named "key" that are no secret, a form field's own name for one.)
const settings = new Set(JSON.parse(process.env.ALLOWF_SETTINGS ?? "[]"))
const cookies = JSON.parse(process.env.ALLOWF_COOKIES ?? "[]")

function offending(value: unknown, path: string, out: string[]) {
  if (Array.isArray(value)) value.forEach((item, i) => offending(item, `${path}[${i}]`, out))
  else if (value && typeof value === "object")
    for (const [name, field] of Object.entries(value as Record<string, unknown>)) {
      if (keys.has(name)) out.push(`${path}.${name}`)
      else if (name === "headers" && field && typeof field === "object" && Object.keys(field).length > 0)
        out.push(`${path}.headers`)
      offending(field, `${path}.${name}`, out)
    }
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.ALLOWF_EXE })
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    if (cookies.length > 0) await context.addCookies(cookies)
    const page = await context.newPage()
    const origin = new URL(process.env.ALLOWF_URL ?? "").origin
    const pending: Promise<void>[] = []
    const calls: string[] = []
    const leaks: string[] = []
    const fields: string[] = []
    let scanned = 0
    page.on("response", (res: any) => {
      const url = new URL(res.url())
      if (url.origin !== origin) return
      const call = `${res.status()} ${res.request().method()} ${url.pathname}`
      calls.push(call)
      if (url.pathname === "/api/event") return
      pending.push(
        res.body().then(
          (body: Buffer) => {
            scanned += 1
            if (secret && body.includes(Buffer.from(secret))) leaks.push(call)
            if (modelSecret && body.includes(Buffer.from(modelSecret))) leaks.push(call)
            const type = String(res.headers()["content-type"] ?? "")
            if (!type.includes("json") || !settings.has(url.pathname)) return
            try {
              const out: string[] = []
              offending(JSON.parse(body.toString("utf8")), url.pathname, out)
              fields.push(...out)
            } catch {}
          },
          () => {},
        ),
      )
    })
    const pageerrors: string[] = []
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 300)))
    await page.goto(process.env.ALLOWF_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const result: Record<string, unknown> = { ok: true, mode, pageerrors }
    if (mode === "new") {
      // The web app's own New session: the control of the session page opens a draft, and the first message
      // makes the session with the web app's own call.
      await page.locator('[contenteditable="true"]').first().waitFor({ timeout: 60000 })
      await page.waitForTimeout(2000)
      await page.locator('button[aria-label="New session"]').first().click({ timeout: 10000 })
      await page.waitForURL(/\/new-session/, { timeout: 30000 })
      const box = page.locator('[contenteditable="true"]').first()
      await box.waitFor({ timeout: 60000 })
      await page.waitForTimeout(2000)
      await box.click()
      await page.keyboard.type("Who owes me money?")
      await page.keyboard.press("Enter")
      await page.getByText("Hello from the stand-in.").first().waitFor({ timeout: 90000 })
    } else {
      await page.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
      const first = page.locator('[data-component="erpclaw-books-card"]').first()
      const button = mode === "yes" ? "books-card-yes" : "books-card-no"
      const said = mode === "yes" ? "You said yes" : "You said no"
      await first.locator(`[data-slot="${button}"]`).waitFor({ timeout: 30000 })
      await first.locator(`[data-slot="${button}"]`).click({ timeout: 10000 })
      await first.locator('[data-slot="books-card-state"]', { hasText: said }).waitFor({ timeout: 30000 })
    }
    await page.waitForTimeout(3000)
    await Promise.all(pending)
    Object.assign(result, { calls: Array.from(new Set(calls)), leaks, fields, scanned })
    console.log("ALLOWF-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("ALLOWF-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_flow_browser(tmp_path: Path, url: str, mode: str, secret: str, cookies: list,
                      model_secret: str = "") -> dict:
    src = _resolve_source_dir()
    mods = src / "packages" / "app" / "node_modules"
    if not (mods / "@playwright" / "test" / "package.json").is_file():
        pytest.skip("opencode source folder has no installed @playwright/test")
    work = Path(tempfile.mkdtemp(prefix=f"allow-flow-{mode}-", dir=tmp_path))
    (work / "node_modules").symlink_to(mods)
    (work / "flow.ts").write_text(FLOW_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env.update({"ALLOWF_EXE": _chromium_exe(), "ALLOWF_URL": url, "ALLOWF_MODE": mode,
                "ALLOWF_SECRET": secret, "ALLOWF_MODEL_SECRET": model_secret,
                "ALLOWF_KEYS": json.dumps(sorted(KEY_FIELDS)),
                "ALLOWF_SETTINGS": json.dumps(sorted(path for _m, path in SETTINGS_ANSWERS)),
                "ALLOWF_COOKIES": json.dumps(cookies)})
    r = subprocess.run([_resolve_bun(), "flow.ts"], cwd=work, capture_output=True, text=True,
                       timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("ALLOWF-RESULT "):] for line in out.splitlines() if line.startswith("ALLOWF-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), data
    assert data["pageerrors"] == [], data["pageerrors"]
    # The browser chat needs no refused route: no answer of the chat origin is an error.
    assert [call for call in data["calls"] if int(call.split(" ", 1)[0]) >= 400] == [], data["calls"]
    return data


class _EventTap:
    """Reads the chat server's event stream with the password until stopped."""

    def __init__(self, base: str, password: str):
        import http.client
        import threading

        self.data = bytearray()
        self.status = None
        parts = urllib.parse.urlsplit(base)
        self._conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
        self._conn.request("GET", "/api/event", headers={
            "Accept": "text/event-stream",
            "Authorization": "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()})
        self._response = self._conn.getresponse()
        self.status = self._response.status
        self._conn.sock.settimeout(None)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        try:
            while True:
                chunk = self._response.read1(65536)
                if not chunk:
                    return
                self.data += chunk
        except Exception:
            return

    def stop(self) -> bytes:
        time.sleep(1)
        try:
            self._conn.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        self._thread.join(10)
        self._conn.close()
        return bytes(self.data)


def _books_call(chat_base: str, method: str, path: str, body=None, cookies=None):
    """A call of the books proxy: (status, set-cookie headers, body bytes)."""
    headers = {"Content-Type": "application/json"}
    if cookies:
        jar = {c["name"]: c["value"] for c in cookies}
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        headers["X-CSRF"] = jar.get("erpclaw_csrf", "")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(chat_base + path, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.headers.get_all("Set-Cookie") or [], response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, [], exc.read()


def _cookies_of(set_cookies: list[str]) -> list[dict]:
    out = []
    for header in set_cookies:
        name, _, value = header.split(";", 1)[0].partition("=")
        if name.strip() in ("erpclaw_session", "erpclaw_csrf"):
            out.append({"name": name.strip(), "value": value.strip(), "domain": "127.0.0.1", "path": "/"})
    return out


def _api_get(chat, path: str):
    headers = {"Accept": "application/json",
               "Authorization": "Basic " + base64.b64encode(f"opencode:{chat._password}".encode()).decode()}
    request = urllib.request.Request(chat._base_url + path, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _offending_fields(value, path: str = "") -> list[str]:
    out: list[str] = []
    if isinstance(value, list):
        for i, item in enumerate(value):
            out += _offending_fields(item, f"{path}[{i}]")
    elif isinstance(value, dict):
        for name, field in value.items():
            if name in KEY_FIELDS:
                out.append(f"{path}.{name}")
            elif name == "headers" and isinstance(field, dict) and field:
                out.append(f"{path}.headers")
            out += _offending_fields(field, f"{path}.{name}")
    return out


def test_live_a_session_the_web_app_makes_offers_the_model_only_the_books_tools(tmp_path, monkeypatch):
    """The web app's own New session call (its own
    body) still gives the model the books tools and nothing else."""
    import test_books_card as C

    books, chat, _sid, mock_server, _public_url, server_proc = C._start_world(
        tmp_path, "allownew", [{"text": "Hello from the stand-in."}] * 4, monkeypatch)
    try:
        before = json.loads(_api_get(chat, "/api/session")[1])["data"]
        seen = _run_flow_browser(tmp_path, C._session_url(chat, _sid), "new", books.token, [])
        assert "200 POST /api/session" in seen["calls"], seen["calls"]
        assert seen["leaks"] == [] and seen["fields"] == [], seen
        after = json.loads(_api_get(chat, "/api/session")[1])["data"]
        made = [s for s in after if s["id"] not in {b["id"] for b in before}]
        assert len(made) == 1, (before, after)
        with mock_server.lock:
            requests = list(mock_server.requests)
        assert requests, "the web app's message never reached the stand-in model"
        for body in requests:
            names = sorted(tool.get("function", {}).get("name", "") for tool in body.get("tools") or [])
            assert names, "the model was offered no tool: the books tools are missing"
            assert all(name.startswith("books_") for name in names), names
    finally:
        C._stop_world(books, chat, mock_server, server_proc)


def test_live_the_books_token_is_in_no_answer_of_the_recorded_flow(tmp_path, monkeypatch):
    """Sign-in, a read, a card with Yes, a card with No,
    a refusal and sign-out. The books token's bytes and a planted made-up
    model key are in no answer: every answer body the browser got, the
    event stream, every allowed GET route with this run's ids, the books
    proxy's answers and `GET /api/config` (refused). No settings answer
    (agent, model, provider, integration, mcp) holds a headers value or a
    key field."""
    import test_books_card as C

    model_secret = "planted-key"
    real_render = S.render

    def planted_render(*args, **kwargs):
        made = real_render(*args, **kwargs)
        made["providers"]["mock"]["settings"]["apiKey"] = model_secret
        return made

    monkeypatch.setattr(S, "render", planted_render)

    bad_fields = {"customer": "Acme Corporation", "items": [
        {"item": "Copper Wire", "quantity": "2", "warehouse": "East Wing"}]}
    script = [
        {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}}, {"text": ""},
        {"call": {"name": "books_create_invoice", "arguments": dict(C.INVOICE_FIELDS)}}, {"text": ""},
        {"call": {"name": "books_create_invoice", "arguments": dict(C.INVOICE_FIELDS)}}, {"text": ""},
        {"call": {"name": "books_create_invoice", "arguments": bad_fields}}, {"text": ""},
    ]
    books, chat, sid, mock_server, _public_url, server_proc = C._start_world(
        tmp_path, "allowflow", script, monkeypatch)
    tap = None
    answers: dict[str, bytes] = {}
    try:
        secret = books.token
        assert secret and len(secret) > 16
        assert chat._settings["providers"]["mock"]["settings"]["apiKey"] == model_secret
        tap = _EventTap(chat._base_url, chat._password)
        assert tap.status == 200, tap.status
        # Sign-in through the books proxy.
        status, set_cookies, body = _books_call(chat._base_url, "POST", "/books/api/sign-in",
                                                {"name": "owner", "code": C._mint_code(books, "owner")})
        assert status == 200, (status, body[:300])
        answers["POST /books/api/sign-in"] = body
        cookies = _cookies_of(set_cookies)
        assert {c["name"] for c in cookies} == {"erpclaw_session", "erpclaw_csrf"}, cookies
        # A read.
        chat.prompt(sid, "How much do my customers owe me?")
        assert chat.wait_idle(sid, 120), "the read turn did not end"
        # A card with Yes, in the browser.
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        first = C._wait_for_form(chat)
        yes = _run_flow_browser(tmp_path, C._session_url(chat, sid), "yes", secret, cookies,
                                model_secret=model_secret)
        assert chat.wait_idle(sid, 120), "the turn did not end after Yes"
        # A card with No, in the browser.
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        from tests.support import chatcheck
        second = chatcheck.wait_for_form(chat, {first["id"]}, 120)
        assert second, "no second card appeared"
        no = _run_flow_browser(tmp_path, C._session_url(chat, sid), "no", secret, cookies,
                               model_secret=model_secret)
        assert chat.wait_idle(sid, 120), "the turn did not end after No"
        # A refusal.
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire from the East Wing warehouse.")
        assert chat.wait_idle(sid, 120), "the refusal turn did not end"
        kinds = [json.loads(part["text"]).get("kind") for part in C._tool_parts(chat.raw_messages(sid))]
        assert sorted(kinds) == ["declined", "posted", "read", "refusal"], kinds
        # Every allowed GET route of the list, with this run's ids, and the refused configuration.
        status, body = _api_get(chat, "/api/config")
        assert (status, body.decode()) == (403, REFUSAL)
        answers["GET /api/config"] = body
        for method, pattern in sorted(_list_lines("ALLOWED")):
            if method != "GET" or pattern == "/api/event":
                continue
            path = pattern.replace(":sessionID", sid)
            if pattern == "/api/worktree":
                # The web app names its project (the list of /api/project, which sorts first).
                projects = json.loads(answers["GET /api/project"])
                projects = projects.get("data", projects) if isinstance(projects, dict) else projects
                project = projects[0] if isinstance(projects, list) else projects
                path += "?projectID=" + urllib.parse.quote(project["id"])
            status, body = _api_get(chat, path)
            assert status == 200, (path, status, body[:300])
            answers[f"GET {path}"] = body
            if (method, pattern) in SETTINGS_ANSWERS:
                assert _offending_fields(json.loads(body)) == [], (path, _offending_fields(json.loads(body)))
        # Sign-out through the books proxy.
        status, _set, body = _books_call(chat._base_url, "POST", "/books/api/sign-out", {}, cookies)
        assert status in (200, 204), (status, body[:300])
        answers["POST /books/api/sign-out"] = body
    finally:
        events = tap.stop() if tap is not None else b""
        C._stop_world(books, chat, mock_server, server_proc)
    assert len(events) > 1000, "the event stream carried nothing"
    needle = secret.encode()
    assert needle not in events, "the books token is in the event stream"
    assert [name for name, body in answers.items() if needle in body] == []
    planted = model_secret.encode()
    assert planted not in events, "the model key is in the event stream"
    assert [name for name, body in answers.items() if planted in body] == []
    for seen in (yes, no):
        assert seen["scanned"] > 20, seen["scanned"]
        assert seen["leaks"] == [], seen["leaks"]
        assert seen["fields"] == [], seen["fields"]
    assert any("/books/api/cards/" in call for call in yes["calls"]), yes["calls"]
    assert any("/books/api/cards/" in call for call in no["calls"]), no["calls"]
