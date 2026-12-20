"""After a load, the chat's next model request carries the refreshed tool list.

The fault: with the loader on, the books server sends
``notifications/tools/list_changed`` inside the ``load_tools`` call and waits
for the chat's ``tools/list`` read before it answers. The chat refreshes that
server's list in the background, and the next step of the session did not wait
for that refresh, so the model request went with the stale core list, the chat
refused the area tool on its own side (``No tool named ... is currently
available``), and the turn ended. Under load the refresh landed after the
request was built.

One new patch on top, ``25-erpclaw-tool-list-refresh.patch``: after a tool
call of an MCP server during which that server announced a tool list change,
the next model request waits until the refreshed list is in the chat's tool
set, at most 30 s (named once in the patch). A refresh that fails, or is still
late, goes with the list it has, as today, with one log line.

Static checks and the patch's own ``bun`` suite run on a copy of the pinned
source with every patch applied in name order. The live check needs
``ERPCLAW_CHAT_PATH`` (the built program) and a stand-in MCP server whose tool
list answers late after its ``list_changed``: without the patch the next
request lacks the new tool (the race, reproduced); with it the request has it.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
import consent_stand_in  # noqa: E402
from test_books_display import LIVE_TODAY, _resolve_chat_binary  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCHES_README = PATCHES / "README.md"
PATCH = PATCHES / "25-erpclaw-tool-list-refresh.patch"
PATCH_24 = "24-erpclaw-no-fallback.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

MODULE = "packages/core/src/mcp/erpclaw-tool-list-refresh.ts"
CONNECTION = "packages/core/src/mcp/connection.ts"
POOL = "packages/core/src/mcp/pool.ts"
INDEX = "packages/core/src/mcp/index.ts"
REGISTRY = "packages/core/src/tool/mcp.ts"
BUN_TEST = "packages/core/test/erpclaw-tool-list-refresh.test.ts"
FIXTURE = "packages/core/test/fixture/mcp.ts"
MCP_TEST = "packages/core/test/mcp.test.ts"
PATCH_FILES = {MODULE, CONNECTION, POOL, INDEX, REGISTRY, BUN_TEST, FIXTURE, MCP_TEST}
NEW_FILES = {MODULE, BUN_TEST}
EXPECTED_BUN_PASS = 9

BOUND = "TOOL_LIST_REFRESH_WAIT_MS"
LOG_LINE = "the model request goes with the known tools"
REFUSED = "No tool named"

LOAD = "load"
AREA_TOOL = "area_tool"
CORE_TOOL = "core_tool"
BOOKS_LOAD = "books_load"
BOOKS_AREA = f"books_{AREA_TOOL}"
BOOKS_CORE = f"books_{CORE_TOOL}"
REFRESH_DELAY = 5.0
WAIT_S = 30
MODEL_SCRIPT = [
    {"call": {"name": BOOKS_LOAD, "arguments": {"area": "invoices"}}},
    {"call": {"name": BOOKS_AREA, "arguments": {"invoice": "INV-1"}}},
    {"text": "Recorded."},
]
MOCK = {"providerID": "mock", "id": "mock-small"}


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _patch_files(patch: Path) -> list[str]:
    out = []
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" ")
            assert parts[-1].startswith("b/"), line
            out.append(parts[-1][2:])
    return out


def _added_text(patch: Path, name: str | None = None) -> str:
    out: list[str] = []
    inside = name is None
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = name is None or line.endswith(f" b/{name}")
            continue
        if inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _code(text: str) -> str:
    """The text without its comment lines."""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith(("//", "*", "/*")))


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_25_comes_after_patch_24_and_the_readme_names_it():
    # After patch 24, not necessarily last: a later patch may follow it.
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH_24 in names, names
    assert names.index(PATCH.name) > names.index(PATCH_24), names
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    assert text.index(PATCH.name) > text.index(PATCH_24)
    line = next(one for one in text.splitlines() if PATCH.name in one)
    assert "30 s" in line and "one log line" in line, line


def test_patch_changes_only_its_files():
    assert set(_patch_files(PATCH)) == PATCH_FILES, sorted(_patch_files(PATCH))
    text = PATCH.read_text(encoding="utf-8")
    for name in NEW_FILES:
        assert f"--- /dev/null\n+++ b/{name}" in text, f"{name} is not a new file"
    for name in PATCH_FILES - NEW_FILES:
        assert f"--- a/{name}\n+++ b/{name}" in text, f"{name} is not a change"


def test_the_wait_is_named_once_and_the_log_line_is_written_once():
    code = _code(_added_text(PATCH, MODULE))
    assert len(re.findall(rf"\b{BOUND}\s*=", code)) == 1, code
    assert f"export const {BOUND} = 30_000" in code
    assert code.count("30_000") == 1
    for name in PATCH_FILES - NEW_FILES - {BUN_TEST}:
        other = _code(_added_text(PATCH, name))
        # The wiring names neither the value nor the line: it reads the bound
        # from the module and writes the log line once in the registry.
        assert "30_000" not in other and "30000" not in other, (name, other)
    registry = _added_text(PATCH, REGISTRY)
    assert registry.count(LOG_LINE) == 1, registry
    assert _added_text(PATCH, BUN_TEST).count("30_000") >= 1


def test_the_fix_waits_on_the_refresh_not_a_fixed_sleep():
    src = "\n".join(_code(_added_text(PATCH, name))
                    for name in (MODULE, CONNECTION, POOL, INDEX, REGISTRY))
    # The connection counts each announced refresh, and the registry's flush
    # waits for them before it reconciles.
    assert "announce()" in src and ".settle(" in src
    assert src.count("awaitToolsRefresh") >= 4, src
    # No fixed sleep anywhere in the fix: the only time value is the bound of
    # the wait itself.
    assert "sleep(" not in src and "setTimeout" not in src, src


def test_patch_applies_after_the_other_patches(tmp_path):
    from _opencode_tree import make_tree, remove_tree

    dst = tmp_path / "src"
    make_tree(dst, PIN)
    try:
        patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
        assert PATCH in patches
        for one in patches:
            _run(["git", "-C", str(dst), "apply", str(one)])
    finally:
        remove_tree(dst)


# ---------------------------------------------------------------------------
# The patched source and the patch's own bun suite
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    from _opencode_tree import make_tree, remove_tree

    dst = tmp_path_factory.mktemp("opencode-refresh") / "src"
    make_tree(dst, PIN)
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, [p.name for p in patches]
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def test_the_registry_waits_before_it_reads_the_tools(patched_tree):
    text = (patched_tree / REGISTRY).read_text(encoding="utf-8")
    flush = text[text.index("flush: Effect.gen"):]
    wait = flush.index("yield* mcp.awaitToolsRefresh()")
    read = flush.index("const current = yield* mcp.tools()")
    reconcile = flush.index("yield* reconcile")
    # The wait comes first, so the registry reconciles with the refreshed list.
    assert wait < read < reconcile
    assert LOG_LINE in flush


def test_the_connection_counts_each_announced_refresh(patched_tree):
    text = (patched_tree / CONNECTION).read_text(encoding="utf-8")
    assert "toolsRefresh.announce()" in text
    assert "toolsRefresh.settle(" in text
    assert "awaitToolsRefresh: (waitMs) => toolsRefresh.awaitSettled(waitMs)" in text


def test_the_pool_and_the_service_carry_the_wait(patched_tree):
    pool = (patched_tree / POOL).read_text(encoding="utf-8")
    assert "awaitToolsRefresh: (waitMs) => live().awaitToolsRefresh(waitMs)" in pool
    index = (patched_tree / INDEX).read_text(encoding="utf-8")
    assert "readonly awaitToolsRefresh: (waitMs?: number)" in index
    assert 'Effect.fn("MCP.awaitToolsRefresh")' in index


def test_the_test_fakes_carry_the_wait(patched_tree):
    # Every stand-in MCP service that fakes awaitStartup also fakes the new
    # wait (a mock announces no refresh, so it is ready at once); otherwise
    # the registry's flush would call a method the fake does not have.
    fixture = (patched_tree / FIXTURE).read_text(encoding="utf-8")
    assert 'awaitToolsRefresh: () => Effect.succeed("ready" as const)' in fixture
    fakes = (patched_tree / MCP_TEST).read_text(encoding="utf-8")
    assert fakes.count('awaitToolsRefresh: () => Effect.succeed("ready" as const)') == 3, fakes


def _link_modules(tree: Path) -> None:
    src = _resolve_source_dir()
    if not (src / "packages" / "core" / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def _resolve_bun() -> str:
    from test_books_display import _resolve_bun

    return _resolve_bun()


def test_bun_the_wait_alone(patched_tree):
    _link_modules(patched_tree)
    bun = _resolve_bun()
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "test", "test/erpclaw-tool-list-refresh.test.ts"],
                       cwd=patched_tree / "packages" / "core", env=env,
                       capture_output=True, text=True, timeout=600)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, out[-4000:]
    assert re.search(rf"\b{EXPECTED_BUN_PASS} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


# ---------------------------------------------------------------------------
# Live: the built chat program with a stand-in loading MCP server
# ---------------------------------------------------------------------------

def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _Loader:
    """A stand-in MCP server with a loader, shaped like the books server.

    ``load`` marks the area loaded, sends ``tools/list_changed`` and waits for
    the chat's ``tools/list`` read before it answers. The first list (at
    connect) answers at once; a list after the notice answers REFRESH_DELAY
    late, like under load, so without the patch the next model request is
    built from the stale list.
    """

    def __init__(self, *, port: int | None = None):
        self.loaded = False
        self.notified = threading.Event()
        self.list_requested = threading.Event()
        self.lists: list[dict] = []
        self.calls: list[dict] = []
        self.notify_error: str | None = None
        self.port = port or _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._service = None
        self._thread = None

    def _current(self):
        from mcp.types import Tool

        tools = [
            Tool(name=LOAD, title="Load tools", description="Load an area's tools.",
                 input_schema={"type": "object", "properties": {"area": {"type": "string"}},
                               "required": ["area"]}),
            Tool(name=CORE_TOOL, title="Core tool", description="A tool of the core.",
                 input_schema={"type": "object", "properties": {}}),
        ]
        if self.loaded:
            tools.append(Tool(name=AREA_TOOL, title="Area tool", description="A tool of the area.",
                              input_schema={"type": "object",
                                            "properties": {"invoice": {"type": "string"}},
                                            "required": ["invoice"]}))
        return tools

    async def _list_tools(self, ctx, params):
        from mcp.types import ListToolsResult

        entry = {"asked": time.monotonic(), "answered": None,
                 "refresh": self.notified.is_set()}
        self.lists.append(entry)
        self.list_requested.set()
        if entry["refresh"]:
            await asyncio.sleep(REFRESH_DELAY)
        entry["answered"] = time.monotonic()
        return ListToolsResult(tools=self._current())

    async def _call_tool(self, ctx, params):
        from mcp.types import CallToolResult, TextContent

        if consent_stand_in.is_check(params):
            return consent_stand_in.live_result()
        name = getattr(params, "name", None)
        self.calls.append({"name": name, "arguments": getattr(params, "arguments", None)})
        if name == LOAD:
            self.loaded = True
            self.notified.set()
            try:
                await ctx.session.send_tool_list_changed()
            except Exception as exc:  # keep the failure for the assert, not the log
                self.notify_error = repr(exc)[:300]
            deadline = time.monotonic() + 20
            while not self.list_requested.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            return CallToolResult(content=[TextContent(
                type="text", text=json.dumps({"kind": "loaded", "area": "invoices",
                                              "tools": [AREA_TOOL], "text": "Ready."}))],
                is_error=False)
        if name == AREA_TOOL:
            return CallToolResult(content=[TextContent(type="text", text="recorded")],
                                  is_error=False)
        if name == CORE_TOOL:
            return CallToolResult(content=[TextContent(type="text", text="core")], is_error=False)
        return CallToolResult(content=[TextContent(type="text", text=f"no such tool: {name}")],
                              is_error=True)

    def start(self) -> None:
        import uvicorn
        from mcp.server.lowlevel import NotificationOptions, Server

        class _ServerWithChanged(Server):
            def create_initialization_options(self, notification_options=None, *args, **kwargs):
                return super().create_initialization_options(
                    notification_options or NotificationOptions(tools_changed=True),
                    *args, **kwargs)

        server = _ServerWithChanged("books", on_list_tools=self._list_tools,
                                    on_call_tool=self._call_tool)
        config = uvicorn.Config(server.streamable_http_app(), host="127.0.0.1", port=self.port,
                                log_level="error")
        self._service = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._service.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 20
        while not self._service.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert self._service.started, "the stand-in loader server did not start"

    def stop(self) -> None:
        if self._service is not None:
            self._service.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)


def _chat(tmp_path: Path, name: str, books_url: str, mock_url: str):
    from tests.support import chatdrive

    chat = chatdrive.Chat(
        chat_path=_resolve_chat_binary(),
        books_url=books_url,
        books_token="-".join(["dummy", "entry", "for", "refresh"]),
        books_today=LIVE_TODAY,
        trial_dir=str(tmp_path / name),
        settings=S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url),
        keep_keys=(),
    )
    chat.start()
    return chat


def _tool_names(body) -> set[str]:
    out: set[str] = set()
    for tool in (body.get("tools") if isinstance(body, dict) else None) or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function")
        name = fn.get("name") if isinstance(fn, dict) else tool.get("name")
        if isinstance(name, str):
            out.add(name)
    return out


def _requests(mock) -> list:
    with mock.lock:
        return list(mock.requests)


def _stop(chat, mock, books=None) -> None:
    if chat is not None:
        try:
            chat.stop()
        except Exception:
            pass
    try:
        mock.shutdown()
        mock.server_close()
    except Exception:
        pass
    if books is not None:
        books.stop()


def test_live_next_request_carries_the_refreshed_list(tmp_path):
    """The model loads an area, then calls its tool: the request right after
    the load carries the refreshed list with the area's tool, and the call
    reaches the server. Without the patch that request still carries the
    stale core list and the chat refuses the call on its own side."""
    _resolve_chat_binary()
    books = _Loader()
    books.start()
    mock, mock_url = mock_model_mod.start(MODEL_SCRIPT)
    chat = None
    try:
        chat = _chat(tmp_path, "refresh", books.url, mock_url)
        sid = chat.session("owner", MOCK)
        chat.prompt(sid, "Load the invoices tools and record INV-1.")
        assert chat.wait_idle(sid, 120), "the turn did not end"
        # The load announced a change and the chat read the list again before
        # the load answered, like the books server's load_tools.
        assert books.notify_error is None, books.notify_error
        assert books.list_requested.is_set(), "the chat never read the tools again"
        assert books.loaded, "the load call never ran"
        deadline = time.monotonic() + WAIT_S
        refreshes = []
        while time.monotonic() < deadline:
            refreshes = [entry for entry in books.lists if entry["refresh"]]
            if refreshes and refreshes[0]["answered"] is not None:
                break
            time.sleep(0.1)
        assert refreshes, books.lists
        assert refreshes[0]["answered"] is not None, books.lists
        # The refresh answered late, past any request built without the wait.
        assert refreshes[0]["answered"] - refreshes[0]["asked"] >= REFRESH_DELAY - 1, books.lists
        bodies = _requests(mock)
        assert len(bodies) >= 2, f"the model saw {len(bodies)} requests"
        first, second = _tool_names(bodies[0]), _tool_names(bodies[1])
        assert BOOKS_LOAD in first and BOOKS_CORE in first, sorted(first)
        assert BOOKS_AREA not in first, sorted(first)
        assert BOOKS_AREA in second, (sorted(first), sorted(second))
        assert [call["name"] for call in books.calls] == [LOAD, AREA_TOOL], books.calls
        raw = chat.raw_messages(sid)
        assert REFUSED not in json.dumps(raw), json.dumps(raw)[-3000:]
    finally:
        _stop(chat, mock, books)
