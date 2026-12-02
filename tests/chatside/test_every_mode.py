"""The chat program's allow list is on in every serve mode.

Patch 15 turned the allow list on for plain ``serve`` only
(``allowList: options.mode === "default"``): ``serve --service`` (the
background service that a desktop app starts) and ``serve --stdio`` (the
terminal program's own server) kept every route, the shell and the
stored-credential routes included. All three modes are the same HTTP server
(``--stdio`` writes only its ready line, ``{"url": ...}``, on standard output
and holds its lease on standard input; every request comes over HTTP), so the
allow list now holds in every mode: no mode refuses to start, and none keeps
the full route list.

The answer filter of the settings answers (``withoutSecrets``) drops a stored
credential's fields ``access`` and ``refresh`` too, at any depth (a bun check
inside the existing settings answer test, whose count the allow-list test pins).

The books proxy of patch 12 answers ``/books/...`` before the chat password,
so that a different approver, who has no chat password, reaches the books. A
request without the chat password and without a books session reaches the
books server only to be refused there; a books route that the proxy does not
list is answered 404 by the proxy and never reaches the books server.

Live checks need ``ERPCLAW_CHAT_PATH`` (the built program); the books check
also needs the books server and PostgreSQL, with made-up books. The bun check
runs on a copy of the pinned source with every patch applied.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import settings as S  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402
from test_books_proxy import (  # noqa: E402
    _Drain,
    _cookie_header,
    _cookies_of,
    _free_port,
    _mint_owner_code,
    _no_proxy_env,
    _prepare_card,
    _request,
    _start_books,
    _start_serve,
    _stop,
    _waiting_token,
)
from test_allow_list import (  # noqa: E402
    PIN,
    REFUSAL,
    SERVER_TEST,
    _resolve_bun,
    _resolve_chat_binary,
    _run,
)

PATCHES = REPO / "chatside" / "patches"
ALLOW_PATCH = PATCHES / "15-erpclaw-allow-list.patch"
PROXY_PATCH = PATCHES / "12-erpclaw-books-proxy.patch"
SERVER_PROCESS = "packages/cli/src/server-process.ts"
LIST_FILE = "packages/server/src/erpclaw-allow-list.ts"
PROXY_FILE = "packages/cli/src/services/books-proxy.ts"

START_TIMEOUT = 90.0
LINE_PREFIX = "erpclaw allow list: refused "

# The three modes of `serve` (cli/src/commands/handlers/serve.ts at the pin).
MODES = {"serve": [], "serve --service": ["--service"], "serve --stdio": ["--stdio"]}


def _made_up(*parts: str) -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(["every", "made", "up", *parts])


def _section(patch: Path, name: str) -> str:
    """The part of a patch file that changes one file."""
    out: list[str] = []
    inside = False
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
            continue
        if inside:
            out.append(line)
    assert out, f"{patch.name} changes no {name}"
    return "\n".join(out)


def _added(patch: Path, name: str) -> list[str]:
    return [line[1:] for line in _section(patch, name).splitlines()
            if line.startswith("+") and not line.startswith("+++")]


# ---------------------------------------------------------------------------
# Static: the mode line
# ---------------------------------------------------------------------------

def test_the_patch_sets_the_allow_list_in_every_mode_and_no_mode_decides_it():
    added = _added(ALLOW_PATCH, SERVER_PROCESS)
    settings = [line.strip() for line in added if "allowList" in line]
    assert settings == ["allowList: true,"], settings
    for line in added:
        assert "options.mode" not in line, line
    # The server reads only that option; nothing else in the patch turns it off.
    for name in ("packages/server/src/process.ts", "packages/server/src/routes.ts"):
        for line in _added(ALLOW_PATCH, name):
            if "allowList" in line and "options." in line:
                assert "options.mode" not in line, line


def test_the_readme_line_of_patch_15_names_every_mode():
    line = next(line for line in (PATCHES / "README.md").read_text(encoding="utf-8").splitlines()
                if line.startswith("- 15-erpclaw-allow-list.patch:"))
    assert "`serve --service`" in line and "`serve --stdio`" in line, line
    assert "`access` and `refresh`" in line, line


# ---------------------------------------------------------------------------
# Live: each mode of the built program
# ---------------------------------------------------------------------------

def _refused_calls(marker: Path) -> list[tuple[str, str, object]]:
    """The shell, the stored credentials and other refused routes, each with a plausible body."""
    return [
        ("POST", "/api/shell", {"command": f"touch {marker}-shell"}),
        ("GET", "/api/shell", None),
        ("POST", "/api/session/ses_every/shell", {"command": f"touch {marker}-session-shell"}),
        ("POST", "/api/pty", {}),
        ("GET", "/api/credential", None),
        ("POST", "/api/credential", {"integrationID": "openrouter", "type": "key", "key": _made_up("key")}),
        ("PATCH", "/api/credential/cred_every", {"label": "every"}),
        ("POST", "/api/credential/cred_every/activate", {}),
        ("DELETE", "/api/credential/cred_every", None),
        ("GET", "/api/config", None),
        ("PATCH", "/api/experimental/config", {}),
        ("GET", "/api/fs/read/etc/hostname", None),
        ("GET", "/openapi.json", None),
    ]


def _ready_url(text: str, mode: str) -> str | None:
    for line in text.splitlines():
        if mode == "serve --stdio":
            try:
                ready = json.loads(line)
            except ValueError:
                continue
            if isinstance(ready, dict) and isinstance(ready.get("url"), str):
                return ready["url"].rstrip("/")
        else:
            match = re.search(r"server listening on (\S+)", line)
            if match:
                return match.group(1).rstrip("/")
    return None


def _service_password(trial: Path, pid: int) -> str | None:
    """The password of the service's own registration (what a desktop app reads to connect)."""
    for path in sorted((trial / "state").rglob("service*.json")):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(info, dict) and info.get("pid") == pid and isinstance(info.get("password"), str):
            return info["password"]
    return None


class _Mode:
    """The built program in one mode of `serve`, on loopback, in its own trial folder."""

    def __init__(self, mode: str, trial: Path):
        self.mode = mode
        self.trial = trial
        chat = _resolve_chat_binary()
        env = _no_proxy_env(S.trial_env(str(trial)))
        work = trial / "work"
        cfg = S.render(books_url="http://127.0.0.1:9", model="mock/mock-small", mock_url="http://127.0.0.1:9")
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        self.password = _made_up("password", secrets.token_hex(6))
        env["OPENCODE_PASSWORD"] = self.password
        # `--service` changes to its home folder: the work folder, so the server's own folder is the same.
        env["HOME"] = str(work)
        env["ERPCLAW_BOOKS_TOKEN"] = _made_up("books", "token")
        env["ERPCLAW_TODAY"] = "2026-11-24"
        env["TZ"] = "UTC"
        self.proc = subprocess.Popen(
            [chat, "serve", *MODES[mode], "--hostname", "127.0.0.1", "--port", str(_free_port())],
            env=env, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1)
        self.drain = _Drain(self.proc)
        self.drain.start()
        self.base = None
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and self.proc.poll() is None:
            self.base = _ready_url(self.drain.text(), mode)
            if self.base:
                break
            time.sleep(0.1)
        if self.base is None:
            output = self.drain.text()
            self.close()
            pytest.fail(f"{mode} did not start (exit {self.proc.poll()}): {output[-2000:] or 'no output'}")
        if mode == "serve --service":
            # The service keeps its own password (its settings, or a new one); its registration names it.
            deadline = time.monotonic() + 20
            found = None
            while time.monotonic() < deadline and found is None:
                found = _service_password(trial, self.proc.pid)
                if found is None:
                    time.sleep(0.2)
            if found is None:
                self.close()
                pytest.fail("the service wrote no registration with its password")
            self.password = found

    def call(self, method: str, path: str, body=None, auth: bool = True):
        headers = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = "Basic " + base64.b64encode(
                f"opencode:{self.password}".encode()).decode()
        status, _, raw = _request(method, self.base + path, body, headers)
        return status, raw.decode("utf-8", "replace")

    def close(self):
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()  # the end of the `--stdio` lease
            except OSError:
                pass
        _stop(self.proc)


@pytest.mark.parametrize("mode", list(MODES))
def test_live_every_mode_refuses_the_shell_and_the_stored_credentials(mode, tmp_path):
    marker = tmp_path / "every-marker"
    served = _Mode(mode, tmp_path / "trial")
    try:
        for method, path, body in _refused_calls(marker):
            status, raw = served.call(method, path, body, auth=False)
            assert status == 401, (mode, "no password", method, path, status, raw[:300])
            status, raw = served.call(method, path, body)
            assert (status, raw) == (403, REFUSAL), (mode, method, path, status, raw[:300])
        # The allowed routes still answer.
        assert served.call("GET", "/api/info")[0] == 200
        status, raw = served.call("GET", "/api/location")
        assert status == 200, (mode, status, raw[:300])
        time.sleep(1)
        assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("every-marker")) == []
        # Each refusal wrote one line, with the router's path and no value of the request.
        output = served.drain.text()
        for line in (f"{LINE_PREFIX}route POST /api/shell", f"{LINE_PREFIX}route GET /api/credential",
                     f"{LINE_PREFIX}route POST /api/session/:sessionID/shell",
                     f"{LINE_PREFIX}route DELETE /api/credential/:credentialID"):
            assert line in output, (mode, line, output[-2000:])
        assert served.password not in output
        assert _made_up("key") not in output
    finally:
        served.close()


# ---------------------------------------------------------------------------
# Bun: the answer filter drops `access` and `refresh`
# ---------------------------------------------------------------------------

def test_the_key_list_holds_the_stored_credential_fields():
    added = "\n".join(_added(ALLOW_PATCH, LIST_FILE))
    assert 'export const CREDENTIAL_FIELDS: ReadonlyArray<string> = ["access", "refresh"]' in added
    block = added[added.index("export const KEY_FIELDS"):]
    block = block[:block.index("]")]
    assert "...CREDENTIAL_FIELDS," in block
    test_text = "\n".join(_added(ALLOW_PATCH, "packages/server/" + SERVER_TEST))
    assert 'expect(ErpclawAllowList.KEY_FIELDS).toEqual(expect.arrayContaining(["access", "refresh"]))' in test_text


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    bun = _resolve_bun()
    dst = tmp_path_factory.mktemp("opencode-every") / "src"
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


def test_bun_without_secrets_drops_access_and_refresh_at_any_depth(patched_tree):
    dst, bun, env = patched_tree
    r = subprocess.run([bun, "test", SERVER_TEST, "-t", "a settings answer leaves without headers values and key fields"],
                       cwd=dst / "packages" / "server", env=env, capture_output=True, text=True, timeout=900)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, out[-4000:]
    assert re.search(r"\b1 pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


# ---------------------------------------------------------------------------
# Live: `/books/...` without the chat password and without a books session
# ---------------------------------------------------------------------------

def _proxy_routes() -> set[tuple[str, str]]:
    added = "\n".join(_added(PROXY_PATCH, PROXY_FILE))
    start = added.index("export const ALLOW_LIST")
    block = added[start:added.index("\n]", start)]
    routes = set(re.findall(r'\{ method: "([A-Z]+)", pattern: "([^"]+)" \}', block))
    assert routes, "no route in the proxy's list"
    return routes


# What the books server answers each route of the proxy's list without a books session, the way the chat's web app
# sends it (JSON). The sign-in refuses a made-up name and code; the sign-out refuses a request without its token
# against forged requests (CSRF) and, with one, ends no session, since none is named.
WITHOUT_SESSION = {
    ("POST", "/api/sign-in"): (401, "invalid_sign_in"),
    ("POST", "/api/sign-out"): (403, "forged_request"),
    ("GET", "/api/me"): (401, "sign_in_needed"),
    ("GET", "/api/waiting"): (401, "sign_in_needed"),
    ("GET", "/api/due-work"): (401, "sign_in_needed"),
    ("POST", "/api/due-work/prepare"): (401, "sign_in_needed"),
    ("GET", "/api/cards/{token}"): (401, "sign_in_needed"),
    ("POST", "/api/cards/{token}/yes"): (401, "sign_in_needed"),
    ("POST", "/api/cards/{token}/no"): (401, "sign_in_needed"),
    ("POST", "/api/cards/{token}/change"): (401, "sign_in_needed"),
}

# Routes of the books server that the proxy does not list: the proxy answers them itself.
NOT_LISTED = [
    ("GET", "/waiting"),
    ("GET", "/sign-in"),
    ("GET", "/a/{token}"),
    ("GET", "/exports/every.csv"),
    ("POST", "/upload"),
    ("GET", "/documents/EVERY-1.pdf"),
    ("GET", "/health"),
]


def _post_unfollowed(url: str, body: bytes, headers: dict) -> tuple[int, str | None, bytes]:
    """One POST that follows no redirect (http.client follows nothing, unlike urllib)."""
    import http.client
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
    try:
        conn.request("POST", parts.path + (f"?{parts.query}" if parts.query else ""), body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.getheader("Location"), response.read()
    finally:
        conn.close()


def _chat_auth(kind: str) -> dict:
    if kind == "none":
        return {}
    return {"Authorization": "Basic " + base64.b64encode(f"opencode:{_made_up('wrong')}".encode()).decode()}


def test_books_routes_without_the_chat_password_and_without_a_books_session_are_refused(engine, tmp_path):
    assert set(WITHOUT_SESSION) == _proxy_routes(), "a route of the proxy's list has no expected refusal here"
    _resolve_chat_binary()
    _prepare_card(engine)
    code = _mint_owner_code(engine)
    books_proc, _, books_url = _start_books(open_page=False)
    try:
        proc, _drain, base, _ = _start_serve(_resolve_chat_binary(), str(tmp_path / "trial"),
                                            _made_up("chat", "password"), books_url)
        try:
            # The owner signs in (through the proxy) only to find a real card token and to look at it afterwards.
            status, headers, payload = _request("POST", base + "/books/api/sign-in", {"name": "owner", "code": code})
            assert status == 200, payload[:300]
            owner = _cookie_header(_cookies_of(headers))
            status, _, payload = _request("GET", base + "/books/api/waiting", headers=owner)
            assert status == 200, payload[:300]
            token = _waiting_token(payload)
            status, _, payload = _request("GET", base + f"/books/api/cards/{token}", headers=owner)
            assert status == 200, payload[:300]
            version = json.loads(payload.decode())["version"]

            # A well-formed forged-request token (43 characters, as the books server makes them), made up here.
            csrf = secrets.token_urlsafe(32)
            assert len(csrf) == 43
            bodies = {
                "/api/sign-in": {"name": "owner", "code": _made_up("code")},
                "/api/sign-out": {},
                "/api/cards/{token}/yes": {"version": version, "csrf": csrf},
                "/api/cards/{token}/no": {"version": version, "csrf": csrf},
                "/api/cards/{token}/change": {"version": version, "note": "every made up", "csrf": csrf},
            }
            for kind in ("none", "wrong"):
                for (method, pattern), (want, error) in sorted(WITHOUT_SESSION.items()):
                    path = "/books" + pattern.replace("{token}", token)
                    # A forged-request token in a cookie and in the body, as a caller can make up, but no session.
                    sent = {**_chat_auth(kind), "Cookie": f"erpclaw_csrf={csrf}"} if "cards" in pattern else _chat_auth(kind)
                    status, headers, payload = _request(method, base + path, bodies.get(pattern), sent)
                    where = (kind, method, pattern, status, payload[:300])
                    assert status == want, where
                    assert (headers.get("Content-Type") or "").startswith("application/json"), where
                    assert json.loads(payload.decode()) == {"error": error}, where
                    assert "Set-Cookie" not in headers or "erpclaw_session" not in str(headers.get_all("Set-Cookie")), where

                # The waiting page's own form posts (form body, HTML wanted) go back to its sign-in line.
                for answer in ("yes", "no", "change"):
                    status, location, payload = _post_unfollowed(
                        base + f"/books/api/cards/{token}/{answer}",
                        f"version={version}&csrf={csrf}&note=every".encode(),
                        {**_chat_auth(kind), "Cookie": f"erpclaw_csrf={csrf}",
                         "Content-Type": "application/x-www-form-urlencoded", "Accept": "text/html"})
                    assert (status, location) == (303, "/waiting?answer=sign_in_needed"), (kind, answer, payload[:300])

                # The sign-out with a made-up token pair answers, but ends no session: none is named.
                status, _, payload = _request("POST", base + "/books/api/sign-out", {"csrf": csrf},
                                              {**_chat_auth(kind), "Cookie": f"erpclaw_csrf={csrf}"})
                assert (status, json.loads(payload.decode())) == (200, {"ok": True}), payload[:300]

                # A books route that the proxy does not list never reaches the books server: the proxy's own
                # answer, where the books server would answer each otherwise (a page, a redirect, 401 or 200).
                for method, pattern in NOT_LISTED:
                    status, headers, payload = _request(method, base + "/books" + pattern.replace("{token}", token),
                                                        b"" if method == "POST" else None, _chat_auth(kind))
                    assert (status, payload) == (404, b"not found"), (kind, method, pattern, status, payload[:200])

            # Nothing changed: the card still waits at its version, and the owner's session still works.
            status, _, payload = _request("GET", base + f"/books/api/cards/{token}", headers=owner)
            assert status == 200, payload[:300]
            card = json.loads(payload.decode())
            assert (card["state"], card["version"]) == ("waits", version), card
            status, _, payload = _request("GET", base + "/books/api/me", headers=owner)
            assert (status, json.loads(payload.decode())) == (200, {"name": "owner"})
            # The chat's own API still needs the chat password.
            assert _request("GET", base + "/api/info")[0] == 401
        finally:
            _stop(proc)
    finally:
        _stop(books_proc)
