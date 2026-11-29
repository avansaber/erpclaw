"""The web app makes no outside calls of its own.

Static checks (need the pinned opencode source; without it they skip):
our patch removes each request the page made to an address other than
the chat server that serves it (error reporting, the web search panel,
the favicon and remote media fetches, the contributor count fetch), narrows
the chat API's CORS to the ``serve --cors`` origins, and narrows the page's
own policy.

Serve checks (need ERPCLAW_CHAT_PATH, the built chat program; without it
they skip): the chat API grants no CORS permission to a foreign origin
while its own origin works, and the served page and its scripts hold no
Sentry DSN.

Live check (needs both, plus the playwright driver): a browser session
that loads the page, signs in, opens a session and sends one message to
the stand-in model calls the chat server's own origin only.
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
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "08-erpclaw-web-no-outside-calls.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
BUILD = REPO / "chatside" / "build.sh"

ENTRY = "packages/app/src/entry.tsx"
APP = "packages/app/src/app.tsx"
ERROR_PAGE = "packages/app/src/shell/errors/error.tsx"
COMPOSER_REGION = "packages/app/src/session/composer/session-composer-region.tsx"
REQUESTS_MODEL = "packages/app/src/session/requests/model.ts"
MARKDOWN = "packages/session-ui/src/components/markdown.tsx"
MARKDOWN_CACHE = "packages/session-ui/src/components/markdown-cache.tsx"
PROJECT_AVATAR = "packages/ui/src/data-display/project-avatar/project-avatar.tsx"
CONTRIBUTORS = "packages/app/src/settings/about/contributors.ts"
SITE_ICON = "packages/session-ui/src/sources/site-icon.tsx"
CORS = "packages/server/src/cors.ts"
WEB_UI = "packages/cli/src/services/web-ui.ts"

PATCHED_FILES = [ENTRY, APP, ERROR_PAGE, COMPOSER_REGION, REQUESTS_MODEL,
                 MARKDOWN, MARKDOWN_CACHE, PROJECT_AVATAR, CONTRIBUTORS,
                 SITE_ICON, CORS, WEB_UI]

SERVE_START_TIMEOUT = 90.0


def _made_up() -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(["outside", "made", "up", "test", "only"])


def _dummy_books_entry() -> str:
    return "-".join(["dummy", "entry", "for", "outside", "test"])


MADE_UP = _made_up()


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def test_patch_exists_and_readme_names_it():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "08-erpclaw-web-no-outside-calls.patch"
    r = _run(["git", "apply", "--numstat", str(PATCH)], cwd=REPO)
    for name in PATCHED_FILES:
        assert name in r.stdout, f"{name} is not in the patch:\n{r.stdout}"
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text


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


def _fresh_copy(src, dst):
    dst = Path(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    return dst


def _all_patches():
    return sorted((REPO / "chatside" / "patches").glob("*.patch"),
                  key=lambda p: p.name)


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    return _fresh_copy(src, tmp_path_factory.mktemp("opencode-outside-clean") / "src")


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = _fresh_copy(src, tmp_path_factory.mktemp("opencode-outside-patched") / "src")
    patches = _all_patches()
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def test_patch_applies_after_the_other_patches(tmp_path):
    src = _resolve_source_dir()
    dst = _fresh_copy(src, tmp_path / "src")
    patches = _all_patches()
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])


# ---------------------------------------------------------------------------
# The pin calls outside; the patch turns each call off
# ---------------------------------------------------------------------------

def test_pin_reports_errors_to_sentry(clean_tree):
    entry = (clean_tree / ENTRY).read_text(encoding="utf-8")
    assert "VITE_SENTRY_DSN" in entry
    assert "@sentry/solid" in entry
    app = (clean_tree / APP).read_text(encoding="utf-8")
    assert "captureException" in app
    error = (clean_tree / ERROR_PAGE).read_text(encoding="utf-8")
    assert "@sentry/solid" in error


def test_patched_entry_has_no_sentry_init(patched_tree):
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    entry = (patched_tree / ENTRY).read_text(encoding="utf-8")
    assert "@sentry" not in entry
    assert "VITE_SENTRY_DSN" not in entry
    assert "VITE_SENTRY_ENVIRONMENT" not in entry
    assert "VITE_SENTRY_RELEASE" not in entry


def test_patched_crash_page_sends_no_report(patched_tree):
    app = (patched_tree / APP).read_text(encoding="utf-8")
    assert "captureException" not in app
    assert "@sentry" not in app
    assert "ErrorPage error" in app
    error = (patched_tree / ERROR_PAGE).read_text(encoding="utf-8")
    assert "@sentry" not in error
    assert "captureException" not in error
    assert 'dispatch({ type: "sentry.loaded", enabled: false })' in error


def test_patched_websearch_panel_is_gone(patched_tree):
    region = (patched_tree / COMPOSER_REGION).read_text(encoding="utf-8")
    assert "SessionWebSearchDock" not in region
    assert "session-websearch-dock" not in region
    model = (patched_tree / REQUESTS_MODEL).read_text(encoding="utf-8")
    assert "request: () => undefined" in model
    assert "providers: async () => []" in model
    assert "websearch.providers" not in model


def test_patched_google_favicon_fetch_is_gone(patched_tree):
    text = (patched_tree / MARKDOWN).read_text(encoding="utf-8")
    assert "google.com/s2/favicons" not in text
    start = text.index("function markExternalLinkFavicons")
    body = text[start:text.index("\n}\n", start)]
    assert 'createElement("img")' not in body
    assert "https://" not in body


def test_patched_remote_media_never_loads(patched_tree):
    text = (patched_tree / MARKDOWN_CACHE).read_text(encoding="utf-8")
    assert "stripOutsideMedia" in text
    assert "isOutsideUrl" in text
    assert "node.removeAttribute(\"src\")" in text


def test_patched_project_avatar_is_local(patched_tree):
    text = (patched_tree / PROJECT_AVATAR).read_text(encoding="utf-8")
    assert "https://opencode.ai/favicon.svg" not in text
    assert "OPENCODE_PROJECT_IDS" not in text
    assert "return icon?.url" in text


def test_patched_contributor_count_is_local(patched_tree):
    text = (patched_tree / CONTRIBUTORS).read_text(encoding="utf-8")
    assert "api.github.com" not in text
    assert "Promise.resolve(FALLBACK_OTHER_CONTRIBUTORS)" in text


def test_patched_site_icons_are_letters(patched_tree):
    text = (patched_tree / SITE_ICON).read_text(encoding="utf-8")
    assert "const favicon = () => false" in text


def test_patched_cors_allows_no_foreign_origin(patched_tree):
    text = (patched_tree / CORS).read_text(encoding="utf-8")
    start = text.index("export function isAllowedCorsOrigin")
    body = text[start:text.index("\n}\n", start)]
    assert ".startsWith(" not in body
    assert ".test(" not in body
    assert "tauri" not in body
    assert "if (!input) return true" in body
    assert "return opts?.cors?.includes(input) ?? false" in body
    assert "opencodeOrigin" not in text
    assert "sameHost(input, host)" in text


def test_patched_page_policy_is_narrow(patched_tree):
    text = (patched_tree / WEB_UI).read_text(encoding="utf-8")
    assert "connect-src *" not in text
    assert "connect-src 'self'" in text
    assert "img-src 'self' data: https:" not in text
    assert "img-src 'self' data: blob:" in text


# ---------------------------------------------------------------------------
# build.sh clears every VITE_SENTRY_* variable before the web build
# ---------------------------------------------------------------------------

def _sentry_clearing_lines():
    lines = [line for line in BUILD.read_text(encoding="utf-8").splitlines()
             if "VITE_SENTRY_" in line and not line.lstrip().startswith("#")]
    assert lines, "no VITE_SENTRY_* clearing line in chatside/build.sh"
    return lines


def test_build_clears_every_vite_sentry_variable():
    lines = _sentry_clearing_lines()
    script = "set -euo pipefail\n" + "\n".join(lines) + "\nprintenv | grep -c VITE_SENTRY_ || true\n"
    env = dict(os.environ)
    env["VITE_SENTRY_DSN"] = "https://made-up-dsn-for-a1b2-test@o1.ingest.sentry.io/1"
    env["VITE_SENTRY_ENVIRONMENT"] = "made-up"
    env["VITE_SENTRY_ANYTHING_ELSE"] = "made-up"
    env["KEEP_ME"] = "kept"
    r = subprocess.run(["bash", "-c", script + 'test "${KEEP_ME}" = "kept"'],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, f"the clearing lines failed: {r.stderr.strip()}"
    assert r.stdout.strip().splitlines()[0] == "0", \
        f"a VITE_SENTRY_* variable survived: {r.stdout}"


def test_build_clears_sentry_before_the_web_build():
    text = BUILD.read_text(encoding="utf-8")
    build_at = text.index("bun run packages/cli/script/build.ts")
    for line in _sentry_clearing_lines():
        assert text.index(line) < build_at, f"clearing runs after the build: {line}"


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


def _start_serve(chat_path: str, trial_dir: str, password: str, extra_args=()):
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
        [chat_path, "serve", "--port", str(port), *extra_args],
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


def _request(url: str, password: str | None = None, method: str = "GET",
             headers: dict | None = None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    all_headers = dict(headers or {})
    if password is not None:
        all_headers["Authorization"] = "Basic " + base64.b64encode(
            f"opencode:{password}".encode()).decode()
    request = urllib.request.Request(url, headers=all_headers, method=method)
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.headers, response.read(500000)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(500000)
        except Exception:
            body = b""
        return exc.code, exc.headers, body


def test_api_grants_no_cors_permission_to_a_foreign_origin(tmp_path):
    chat_path = _resolve_chat_binary()
    proc, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        foreign = "http://localhost:9999"
        status, headers, _body = _request(
            base_url + "/api/info", MADE_UP, headers={"Origin": foreign})
        assert status == 200, f"GET /api/info with the password gave {status}"
        assert not headers.get("Access-Control-Allow-Origin"), \
            f"a foreign origin got CORS permission: {headers.get('Access-Control-Allow-Origin')}"
        status, headers, _body = _request(
            base_url + "/api/info", MADE_UP, method="OPTIONS", headers={
                "Origin": foreign,
                "Access-Control-Request-Method": "GET",
            })
        assert not headers.get("Access-Control-Allow-Origin"), \
            "a foreign preflight got CORS permission"
        status, _headers, body = _request(
            base_url + "/api/info", MADE_UP, headers={"Origin": base_url})
        assert status == 200, f"the own origin gave {status}"
        assert json.loads(body.decode("utf-8")).get("version")
    finally:
        _stop(proc)


def test_api_still_honours_serve_cors(tmp_path):
    chat_path = _resolve_chat_binary()
    named = "http://localhost:9999"
    proc, base_url, _port = _start_serve(
        chat_path, str(tmp_path / "trial"), MADE_UP, ["--cors", named])
    try:
        status, headers, _body = _request(
            base_url + "/api/info", MADE_UP, headers={"Origin": named})
        assert status == 200, f"GET /api/info with the password gave {status}"
        assert headers.get("Access-Control-Allow-Origin") == named, \
            "a --cors origin got no CORS permission"
        status, headers, _body = _request(
            base_url + "/api/info", MADE_UP,
            headers={"Origin": "http://localhost:9998"})
        assert status == 200
        assert not headers.get("Access-Control-Allow-Origin"), \
            "an unnamed origin got CORS permission"
    finally:
        _stop(proc)


def _same_origin_scripts(base_url: str, html: bytes) -> list[str]:
    found = []
    for match in re.finditer(rb'''(?:src|href)="([^"]+)"''',
                             html[:500000]):
        raw = match.group(1).decode("utf-8", "replace")
        if raw.startswith(("data:", "blob:", "mailto:")):
            continue
        if raw.startswith(("http://", "https://")):
            continue
        if raw.startswith("//"):
            continue
        found.append(raw)
    return sorted(set(found))


def test_built_page_and_scripts_hold_no_sentry_dsn(tmp_path):
    chat_path = _resolve_chat_binary()
    proc, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        status, headers, html = _request(base_url + "/", None)
        assert status == 200, f"GET / gave {status}"
        policy = headers.get("Content-Security-Policy", "")
        assert "connect-src 'self'" in policy, f"the page policy is wide: {policy}"
        assert "connect-src *" not in policy, f"the page policy is wide: {policy}"
        assert "img-src 'self' data: blob:" in policy, f"the page policy is wide: {policy}"
        bodies = [html]
        for path in _same_origin_scripts(base_url, html):
            _status, _headers, body = _request(base_url + path, None)
            bodies.append(body)
        assert len(bodies) > 1, "the page references no script"
        blob = b"\n".join(bodies).decode("utf-8", "replace")
        assert "VITE_SENTRY" not in blob
        assert "sentry.io" not in blob
        dsn = re.search(r"https://[A-Za-z0-9]{8,}@[A-Za-z0-9._-]+/\d+", blob)
        assert dsn is None, f"a Sentry DSN shape sits in the built page: {dsn.group(0)}"
    finally:
        _stop(proc)


# ---------------------------------------------------------------------------
# Live: a browser session calls the chat server's own origin only
# ---------------------------------------------------------------------------

def _server_key(base_url: str) -> str:
    raw = base64.urlsafe_b64encode(base_url.encode()).decode()
    return raw.rstrip("=")


def _is_own_origin(url: str, own_netloc: str) -> bool:
    from urllib.parse import urlparse

    parts = urlparse(url)
    if parts.scheme in ("data", "blob", "about"):
        return True
    if parts.scheme in ("http", "https", "ws", "wss"):
        return parts.netloc == own_netloc
    return True


def test_live_browser_calls_the_chat_server_only(tmp_path):
    """Load, sign in, open a session, send one message: no outside call.

    Needs ERPCLAW_CHAT_PATH and the playwright driver; without either it
    skips. The stand-in model answers; a dummy MCP server stands in for
    the books server with one tool.
    """
    playwright = pytest.importorskip("playwright.sync_api")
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
    mock_server, mock_url = mock_model_mod.start(
        [{"text": "hello from the stand-in"}])
    chat = None
    browser = None
    try:
        cfg = S.render(books_url=books_url, model="mock/mock-small",
                       mock_url=mock_url)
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
        base_url = chat._base_url
        password = chat._password
        from urllib.parse import urlparse

        own_netloc = urlparse(base_url).netloc
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})

        seen: list[tuple[str, str]] = []
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.on("request", lambda req: seen.append((req.method, req.url)))
            page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
            page.get_by_role("button", name="Use password").click()
            page.fill("#server-connect-password", password)
            page.locator(
                'main[data-component="connect-server"] button[type="submit"]'
            ).click()
            page.wait_for_selector(
                'main[data-component="connect-server"]', state="detached",
                timeout=30000)
            session_url = (f"{base_url}/server/{_server_key(base_url)}"
                           f"/session/{sid}")
            page.goto(session_url, wait_until="domcontentloaded", timeout=30000)
            box = page.get_by_role("textbox").first
            box.wait_for(timeout=30000)
            box.click()
            box.fill("Hello from the live check.")
            box.press("Enter")
            page.get_by_text("hello from the stand-in").first.wait_for(
                timeout=120000)
            page.wait_for_timeout(2000)
            browser.close()
            browser = None

        assert seen, "the network log is empty"
        outside = [(method, url) for method, url in seen
                   if not _is_own_origin(url, own_netloc)]
        assert outside == [], \
            f"the page called outside its own origin: {outside[:10]}"
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass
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
