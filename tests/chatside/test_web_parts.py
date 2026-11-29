"""Our chat patches hold in the web build.

Static checks (need the pinned opencode source; they skip without it,
as the other tests of ``tests/chatside/`` do): every patch of
``chatside/patches/`` applies in name order to a copy of the pin (``git
apply --check``, then apply); the applied tree shows ERPClaw's page
titles, manifest name and local notification icon, and ``serve``
refusing to start without a password; the pin has none of it.

Live checks (need ERPCLAW_CHAT_PATH, the built chat program; without it
they skip): ``/`` answers with ERPClaw's title, the built script names
the local ERPClaw icon (never the outside one), the icon itself is a
PNG the build serves, the manifest names ERPClaw, a books call from a
session on the web-serving ``serve`` carries the model route, ``serve``
with no password (or an empty one) exits naming OPENCODE_SERVER_PASSWORD
and printing no value, ``serve`` with a password starts, and the private
``--stdio`` server still starts with no password (the terminal
program's own path, which does not change).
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

PATCH = REPO / "chatside" / "patches" / "07-erpclaw-web-parts.patch"
PATCHES = REPO / "chatside" / "patches"
PATCHES_README = PATCHES / "README.md"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

ICON_PATH = "packages/app/public/erpclaw-icon-96.png"
ICON_URL = "/erpclaw-icon-96.png"
OLD_ICON_URL = "https://opencode.ai/favicon-96x96-v3.png"

EXPECTED_FILES = [
    "packages/app/index.html",
    "packages/app/manifest.json",
    ICON_PATH,
    "packages/app/src/app.tsx",
    "packages/app/src/runtime/platform/web.ts",
    "packages/app/src/session/route.tsx",
    "packages/cli/src/server-process.ts",
]

SERVE_START_TIMEOUT = 90.0


def _made_up(*words: str) -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(words)


MADE_UP = _made_up("webparts", "made", "up", "test", "only")
DECOY = _made_up("webparts", "decoy", "elsewhere", "made", "up", "value")
DUMMY_BOOKS = _made_up("dummy", "entry", "for", "webparts", "test")


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _resolve_source_dir() -> Path:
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


# ---------------------------------------------------------------------------
# Static: the patch file
# ---------------------------------------------------------------------------

def test_patch_file_exists_and_readme_names_it():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "07-erpclaw-web-parts.patch"
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text


def test_patch_stat_lists_the_seven_files():
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    paths = set()
    for line in r.stdout.splitlines():
        if "|" not in line or "changed" in line:
            continue
        paths.add(line.split("|")[0].strip())
    assert paths == set(EXPECTED_FILES), r.stdout
    assert ICON_PATH in r.stdout


@pytest.fixture(scope="module")
def applied_tree(tmp_path_factory):
    """A copy of the pin with every patch applied in name order."""
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-webparts") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert patches, "no patch files in chatside/patches"
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", "--check", str(one)])
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def test_every_patch_applies_in_name_order(applied_tree):
    """``--check`` then apply, in name order (the fixture)."""
    assert (applied_tree / ICON_PATH).is_file()
    assert PATCH.name > "06-erpclaw-openrouter-chunk-provider.patch"


def test_applied_tree_shows_erpclaw_titles_icon_and_refusal(applied_tree):
    """In source: each web copy the patch changes."""
    index = (applied_tree / "packages/app/index.html").read_text(encoding="utf-8")
    assert "<title data-sm>ERPClaw</title>" in index
    assert "<title data-sm>OpenCode</title>" not in index
    app = (applied_tree / "packages/app/src/app.tsx").read_text(encoding="utf-8")
    assert "<Title>ERPClaw</Title>" in app
    route = (applied_tree / "packages/app/src/session/route.tsx").read_text(encoding="utf-8")
    assert "\u00b7 ERPClaw" in route
    assert "\u00b7 OpenCode" not in route
    manifest = json.loads((applied_tree / "packages/app/manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "ERPClaw"
    assert manifest["short_name"] == "ERPClaw"
    web = (applied_tree / "packages/app/src/runtime/platform/web.ts").read_text(encoding="utf-8")
    assert f'icon: "{ICON_URL}"' in web
    assert OLD_ICON_URL not in web
    raw = (applied_tree / ICON_PATH).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", "the new icon is not a PNG"
    assert b"IHDR" in raw[:32]
    assert len(raw) > 100, "the new icon is empty"
    process = (applied_tree / "packages/cli/src/server-process.ts").read_text(encoding="utf-8")
    assert 'options.mode === "default"' in process
    assert "OPENCODE_SERVER_PASSWORD" in process
    assert "Refusing to start the chat server without a password" in process


def test_pin_lacks_the_new_strings():
    src = _resolve_source_dir()

    def show(path: str) -> str:
        r = _run(["git", "-C", str(src), "show", f"{PIN}:{path}"])
        return r.stdout

    assert "<Title>ERPClaw</Title>" not in show("packages/app/src/app.tsx")
    assert "\u00b7 ERPClaw" not in show("packages/app/src/session/route.tsx")
    assert "erpclaw-icon-96" not in show("packages/app/src/runtime/platform/web.ts")
    assert "Refusing to start the chat server without a password" not in show(
        "packages/cli/src/server-process.ts")
    r = subprocess.run(["git", "-C", str(src), "ls-tree", "-r", "--name-only",
                        PIN, "--", ICON_PATH],
                       capture_output=True, text=True, check=True)
    assert r.stdout == "", f"the pin already has {ICON_PATH}"


# ---------------------------------------------------------------------------
# Live: serve with a password, answering page and API on one port
# ---------------------------------------------------------------------------

def _write_trial_settings(trial_dir: str):
    env = _no_proxy_env(S.trial_env(trial_dir))
    work = os.path.join(trial_dir, "work")
    cfg = S.render(books_url="http://127.0.0.1:9/", model="mock/mock-small",
                   mock_url="http://127.0.0.1:9/")
    with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    env["ERPCLAW_BOOKS_TOKEN"] = DUMMY_BOOKS
    env["ERPCLAW_TODAY"] = "2026-11-15"
    env["TZ"] = "UTC"
    return env, work


def _start_serve(chat_path: str, trial_dir: str, password: str):
    """Start ``serve`` with no --hostname (the loopback default)."""
    env, work = _write_trial_settings(trial_dir)
    assert "OPENCODE_PASSWORD" not in env
    assert "OPENCODE_SERVER_PASSWORD" not in env
    env["OPENCODE_SERVER_PASSWORD"] = password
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
    return proc, base_url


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
                response.read(60000000)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(60000000)
        except Exception:
            body = b""
        return exc.code, exc.headers.get("Content-Type", ""), body


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    chat_path = _resolve_chat_binary()
    proc, base_url = _start_serve(chat_path, str(tmp_path_factory.mktemp("webparts-serve")),
                                  MADE_UP)
    yield base_url
    _stop(proc)


def _served_scripts(base_url: str) -> tuple[str, str]:
    """The served ``/`` HTML and every script it pulls in, recursively."""
    status, _, body = _get(base_url + "/", None)
    assert status == 200, f"GET / gave {status}"
    html = body.decode("utf-8", "replace")
    seen: set[str] = set()
    queue = sorted(set(re.findall(r'src="(/[^"]+\.js[^"]*)"', html)))
    queue += sorted(set(re.findall(r'href="(/[^"]+\.js[^"]*)"', html)))
    texts = []
    while queue and len(seen) < 500:
        src = queue.pop(0)
        if src in seen:
            continue
        seen.add(src)
        status, _, data = _get(base_url + src, None)
        assert status == 200, f"GET {src} gave {status}"
        text = data.decode("utf-8", "replace")
        texts.append(text)
        # Chunk maps name their files with or without the leading slash.
        for ref in set(re.findall(r"/?_assets/[A-Za-z0-9._-]+\.js", text)):
            ref = ref if ref.startswith("/") else "/" + ref
            if ref not in seen:
                queue.append(ref)
    assert texts, "the served / references no script"
    assert not queue, f"the crawl stopped early with {len(queue)} scripts left"
    return html, "\n".join(texts)


def _unescaped(text: str) -> str:
    return text.replace("\\u00b7", "\u00b7").replace("\\u00B7", "\u00b7")


def test_served_page_title_is_erpclaw(served):
    """The page title at ``/`` is ERPClaw's."""
    status, content_type, body = _get(served + "/", None)
    assert status == 200, f"GET / gave {status}"
    assert "text/html" in content_type.lower(), content_type
    html = body.decode("utf-8", "replace")
    assert "<title data-sm>ERPClaw</title>" in html
    assert "<title data-sm>OpenCode</title>" not in html
    assert 'id="root"' in html


def test_served_icon_is_a_local_erpclaw_png(served):
    """The icon is ERPClaw's own, served by the build."""
    status, content_type, body = _get(served + ICON_URL, None)
    assert status == 200, f"GET {ICON_URL} gave {status}"
    assert "image/png" in content_type.lower(), content_type
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(body) > 100
    _, scripts = _served_scripts(served)
    assert ICON_URL in scripts, "no built script names the local icon"
    assert OLD_ICON_URL not in scripts, "a built script still names the outside icon"


def test_served_manifest_names_erpclaw(served):
    """The web copy of the name in the manifest."""
    status, _, body = _get(served + "/site.webmanifest", None)
    assert status == 200, f"GET /site.webmanifest gave {status}"
    manifest = json.loads(body.decode("utf-8"))
    assert manifest["name"] == "ERPClaw", manifest
    assert manifest["short_name"] == "ERPClaw", manifest


def test_served_bundle_carries_the_session_title_copy(served):
    """The web copy of the session title shows ERPClaw."""
    _, scripts = _served_scripts(served)
    assert "ERPClaw" in scripts
    plain = _unescaped(scripts)
    assert "\u00b7 ERPClaw" in plain, "no built script names the ERPClaw session title"
    assert "\u00b7 OpenCode" not in plain, "a built script still names the old session title"


def _headless_shell_binary() -> str | None:
    # The headless shell only: full Chromium stalls on this page, while the
    # shell renders it (scripts run) and answers in seconds.
    cands = sorted(Path.home().glob(
        ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))
    for cand in cands:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def test_rendered_page_title_is_erpclaw(served, tmp_path):
    """The page title in a real browser is ERPClaw's."""
    chrome = _headless_shell_binary()
    if chrome is None:
        pytest.skip("no Playwright headless shell on this machine")
    profile = tmp_path / "profile"
    profile.mkdir()
    r = subprocess.run(
        [chrome, "--no-sandbox", "--no-first-run", "--disable-gpu",
         "--disable-dev-shm-usage", f"--user-data-dir={profile}",
         "--virtual-time-budget=15000", "--dump-dom", served + "/"],
        capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"chromium failed: {r.stderr[-2000:]}"
    # The served head holds "<Title>" inside a comment; drop comments first.
    dom = re.sub(r"<!--.*?-->", "", r.stdout, flags=re.DOTALL)
    titles = re.findall(r"<title[^>]*>([^<>]*)</title>", dom, flags=re.IGNORECASE)
    assert titles, "no title in the rendered page"
    assert [title.strip() for title in titles] == ["ERPClaw"] * len(titles), titles


# ---------------------------------------------------------------------------
# Live: a books call from a web session carries the route
# ---------------------------------------------------------------------------

def test_books_call_from_a_web_session_carries_the_route(tmp_path):
    """The web app's API session sends ``mock/mock-small``.

    The session runs on the same ``serve`` that answers ``/`` with the web
    app (checked first): the web app's API. A dummy MCP server records the
    metadata of each tools/call; the stand-in model answers with one books
    tool call. The form of ``test_chatside_route_header.py``.
    """
    import json as _json

    from tests.support import chatdrive

    from mcp.server.lowlevel import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    chat_path = _resolve_chat_binary()
    recorded: list = []

    async def _list_tools(ctx, params):
        return ListToolsResult(tools=[Tool(
            name="get_metric", title="Get metric",
            description="Get a business figure.",
            input_schema={"type": "object", "properties": {
                "metric": {"type": "string"}}, "required": ["metric"]})])

    async def _call_tool(ctx, params):
        try:
            meta = dict(ctx.meta) if ctx.meta else {}
        except Exception:
            meta = {"unreadable": True}
        recorded.append(meta)
        return CallToolResult(
            content=[TextContent(type="text", text=_json.dumps(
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
    mock_server, mock_url = mock_model_mod.start([
        {"call": {"name": "books_get_metric",
                  "arguments": {"metric": "receivables"}}},
        {"text": "done"},
    ])
    chat = None
    try:
        cfg = S.render(books_url=books_url, model="mock/mock-small",
                       mock_url=mock_url)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_url,
            books_token=DUMMY_BOOKS,
            books_today="2026-11-15",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        try:
            base = chat._base_url
            assert base, "the chat server reports no address"
            status, content_type, body = _get(base + "/", None)
            assert status == 200, f"the session's server answers / with {status}"
            assert "text/html" in content_type.lower(), content_type
            assert b"<title data-sm>ERPClaw</title>" in body
            sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
            chat.prompt(sid, "How much do our customers owe us in total?")
            try:
                chat.wait_idle(sid, 90)
            except Exception:
                pass
            time.sleep(1)
        finally:
            try:
                chat.stop()
            except Exception:
                pass
        assert recorded, "the dummy MCP server saw no tool call"
        assert any(isinstance(entry, dict)
                   and entry.get("erpclaw/route") == "mock/mock-small"
                   for entry in recorded), \
            f"no route in recorded metadata: {recorded}"
    finally:
        try:
            mock_server.shutdown()
            mock_server.server_close()
        except Exception:
            pass
        service.should_exit = True
        thread.join(timeout=10)


# ---------------------------------------------------------------------------
# Live: serve never starts without a password
# ---------------------------------------------------------------------------

def _refusal_run(chat_path: str, trial_dir: str, extra_env: dict):
    env, work = _write_trial_settings(trial_dir)
    env.update(extra_env)
    port = _free_port()
    proc = subprocess.run(
        [chat_path, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
        env=env, cwd=work, capture_output=True, text=True, timeout=180)
    return proc


def _assert_refusal(proc, decoy: str):
    combined = (proc.stdout or "") + (proc.stderr or "")
    assert proc.returncode != 0, "serve started without a password"
    assert "OPENCODE_SERVER_PASSWORD" in combined, \
        f"the error names no setting: {combined[-1500:]}"
    assert decoy not in combined, "the error or the log prints a value"
    assert "server password" not in combined, \
        "serve printed a password line while refusing"


def test_serve_refuses_with_no_password(tmp_path):
    """No password, no server; no value is printed."""
    chat_path = _resolve_chat_binary()
    env_extra = {"DECOY_ELSEWHERE": DECOY}
    proc = _refusal_run(chat_path, str(tmp_path / "trial"), env_extra)
    _assert_refusal(proc, DECOY)


@pytest.mark.parametrize("name", ["OPENCODE_SERVER_PASSWORD", "OPENCODE_PASSWORD"])
def test_serve_refuses_with_an_empty_password(tmp_path, name):
    """An empty password is no password."""
    chat_path = _resolve_chat_binary()
    proc = _refusal_run(chat_path, str(tmp_path / "trial"),
                        {name: "", "DECOY_ELSEWHERE": DECOY})
    _assert_refusal(proc, DECOY)


def test_serve_starts_with_a_password(served):
    """With a password, ``serve`` answers the API."""
    status, _, body = _get(served + "/api/info", MADE_UP)
    assert status == 200, f"GET /api/info with the password gave {status}"
    info = json.loads(body.decode("utf-8"))
    assert info.get("version"), info


def test_private_server_starts_with_no_password(tmp_path):
    """The terminal program's own server does not change.

    ``serve --stdio`` (how the terminal program starts its private server)
    still reports its address with no password anywhere in the environment.
    """
    chat_path = _resolve_chat_binary()
    env, work = _write_trial_settings(str(tmp_path / "trial"))
    assert "OPENCODE_PASSWORD" not in env
    assert "OPENCODE_SERVER_PASSWORD" not in env
    proc = subprocess.Popen(
        [chat_path, "serve", "--stdio", "--port", "0"],
        env=env, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, bufsize=1)
    lines: list[str] = []
    errors: list[str] = []

    def _read():
        try:
            lines.append(proc.stdout.readline())
        except Exception as exc:
            errors.append(str(exc))

    reader = threading.Thread(target=_read, daemon=True)
    try:
        reader.start()
        reader.join(timeout=60)
        assert lines and lines[0].strip(), "the private server printed no address"
        ready = json.loads(lines[0])
        assert str(ready.get("url", "")).startswith("http://127.0.0.1"), ready
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=30)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            _, stderr = proc.communicate(timeout=10)
        except Exception:
            stderr = ""
        assert "OPENCODE_SERVER_PASSWORD" not in (stderr or ""), \
            "the private server refused without a password"
