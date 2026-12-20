"""A session's first turn waits until the books tools have arrived.

The fault: under load the chat server took
3,726 ms to list the books server's tools, past the 2 s that the pinned
chat program waits for an MCP server still connecting, so the first prompt
went to the model without the books tools and the model's call was refused
(``No tool named "books_create_invoice" is currently available``).

One new patch on top, ``22-erpclaw-books-ready.patch``, in the chat
server's start of a session only, the same for every model: a session's
first turn (no answer in it yet) waits, before it selects its tools, until
every configured MCP server that is not disabled is connected with its
tool list; a server whose attempt ended without connecting is asked once
more. The wait is bounded (30 s, named once in the patch). A server still
connecting when it ends: the person's message is delivered, the turn does
not go to the model and ends with one plain line, "The books are not
reachable yet; try again in a moment.". A books server already connected
adds no wait, and later turns are as before. A books server that nothing
answers at all (no listener) keeps today's turn: the smoke test of the
build and the live tests without a books server need the model's answer.

Static checks and the patch's own ``bun`` suite run on a copy of the
pinned source with every patch applied in name order. Live checks need
``ERPCLAW_CHAT_PATH`` (the built program) and a stand-in books MCP server
whose tool list answers late, or only once the test releases it.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.support.ports import closed_port

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
import consent_stand_in  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402
from test_books_display import (  # noqa: E402
    LIVE_TODAY,
    _browser_dir,
    _chromium_exe,
    _resolve_bun,
    _resolve_chat_binary,
    _session_url,
)

PATCHES = REPO / "chatside" / "patches"
PATCHES_README = PATCHES / "README.md"
PATCH = PATCHES / "22-erpclaw-books-ready.patch"
PATCH_21 = "21-erpclaw-books-panel.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

READY = "packages/core/src/session/runner/erpclaw-books-ready.ts"
RUNNER = "packages/core/src/session/runner/llm.ts"
BUN_TEST = "packages/core/test/erpclaw-books-ready.test.ts"
PATCH_FILES = {READY, RUNNER, BUN_TEST}
NEW_FILES = {READY, BUN_TEST}
EXPECTED_BUN_PASS = 10

LINE = "The books are not reachable yet; try again in a moment."
LINE_TYPE = "erpclaw.books-not-ready"
REFUSED = "is currently available"
WAIT_S = 30

TOOL = "get_metric"
BOOKS_TOOL = f"books_{TOOL}"
TOOL_TEXT = json.dumps({"kind": "read", "action": TOOL, "text": "1.00",
                        "data": {"value": "1.00"}, "amounts": [], "source": None})
MODEL_SCRIPT = [
    {"call": {"name": BOOKS_TOOL, "arguments": {"metric": "receivables"}}},
    {"text": "Your customers owe 1.00."},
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

def test_patch_22_comes_after_patch_21_and_the_readme_names_it():
    # After patch 21, not necessarily last: a later patch may follow it.
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH_21 in names, names
    assert names.index(PATCH.name) > names.index(PATCH_21), names
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    assert text.index(PATCH.name) > text.index(PATCH_21)
    line = next(one for one in text.splitlines() if PATCH.name in one)
    assert LINE in line and "30 s" in line, line


def test_patch_changes_only_its_files():
    assert set(_patch_files(PATCH)) == PATCH_FILES, sorted(_patch_files(PATCH))
    text = PATCH.read_text(encoding="utf-8")
    for name in NEW_FILES:
        assert f"--- /dev/null\n+++ b/{name}" in text, f"{name} is not a new file"
    assert f"--- a/{RUNNER}\n+++ b/{RUNNER}" in text


def test_the_wait_is_named_once_and_the_line_is_written_once():
    code = _code(_added_text(PATCH, READY))
    assert len(re.findall(r"\bBOOKS_READY_WAIT_MS\s*=", code)) == 1, code
    assert "export const BOOKS_READY_WAIT_MS = 30_000" in code
    assert code.count("30_000") == 1
    assert code.count(LINE) == 1
    runner = _code(_added_text(PATCH, RUNNER))
    # The runner names neither the value nor the line: it reads both from the module.
    assert "30_000" not in runner and "30000" not in runner
    assert LINE not in runner
    assert "ErpclawBooksReady.BOOKS_NOT_READY_TEXT" in runner
    assert "ErpclawBooksReady.wait(mcp)" in runner


def test_the_patch_is_the_same_for_every_model_and_reads_no_words():
    added = _added_text(PATCH).lower()
    for name in ("haiku", "sonnet", "gemma", "qwen", "claude", "anthropic",
                 "openrouter", "ollama", "gemini", "gpt"):
        assert name not in added, name
    code = _code(_added_text(PATCH, READY) + "\n" + _added_text(PATCH, RUNNER))
    # No pattern on any text: the wait reads the servers' status only.
    for marker in ("RegExp", ".match(", ".test(", ".search(", ".includes("):
        assert marker not in code, marker


# ---------------------------------------------------------------------------
# The patched source and the patch's own bun suite
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-ready") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, [p.name for p in patches]
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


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


def test_the_first_turn_waits_before_it_selects_its_tools(patched_tree):
    text = (patched_tree / RUNNER).read_text(encoding="utf-8")
    ready = text.index("const ready = yield* restore(")
    wait = text.index("yield* booksReady(sessionID)", ready)
    select = text.index("const selected = yield* prepareContext(sessionID)", ready)
    promote = text.index("SessionInbox.promote(", ready)
    late = text.index('if (books === "late")', ready)
    load = text.index("context.load(selected)", ready)
    # The wait comes first, so the tools are selected after the books arrived; the
    # message is delivered before the late turn ends, and a late turn never loads a model.
    assert wait < select < promote < late < load
    # Only the turn's entry waits: a later step of the turn never does.
    assert "entering && !continuing ? yield* booksReady(sessionID)" in text
    # A session that has had an answer keeps today's turns.
    helper = text[text.index("const booksReady = "):text.index("const prepareContext = ")]
    assert 'eq(SessionMessageTable.type, "assistant")' in helper
    assert helper.index("ErpclawBooksReady.connected(mcp)") < helper.index("SessionMessageTable")


def test_bun_the_wait_alone(patched_tree):
    _link_modules(patched_tree)
    bun = _resolve_bun()
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "test", "test/erpclaw-books-ready.test.ts"],
                       cwd=patched_tree / "packages" / "core", env=env,
                       capture_output=True, text=True, timeout=600)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, out[-4000:]
    assert re.search(rf"\b{EXPECTED_BUN_PASS} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


# ---------------------------------------------------------------------------
# Live: the built chat program with a stand-in books MCP server
# ---------------------------------------------------------------------------

def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _Books:
    """A stand-in books MCP server with one tool.

    Its tool list answers ``delay`` seconds late, and not before
    ``release`` is set. Each tool list records when it was asked and
    answered; each tool call records its arguments.
    """

    def __init__(self, *, delay: float = 0.0, released: bool = True, port: int | None = None):
        self.delay = delay
        self.release = threading.Event()
        if released:
            self.release.set()
        self.lists: list[dict] = []
        self.calls: list[dict] = []
        self.port = port or _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._service = None
        self._thread = None

    async def _list_tools(self, ctx, params):
        from mcp.types import ListToolsResult, Tool

        entry = {"asked": time.monotonic(), "answered": None}
        self.lists.append(entry)
        await asyncio.sleep(self.delay)
        while not self.release.is_set():
            await asyncio.sleep(0.05)
        entry["answered"] = time.monotonic()
        return ListToolsResult(tools=[Tool(
            name=TOOL, title="Get metric", description="Get a business figure.",
            input_schema={"type": "object", "properties": {"metric": {"type": "string"}},
                          "required": ["metric"]})])

    async def _call_tool(self, ctx, params):
        from mcp.types import CallToolResult, TextContent

        if consent_stand_in.is_check(params):
            return consent_stand_in.live_result()
        self.calls.append({"name": getattr(params, "name", None),
                           "arguments": getattr(params, "arguments", None)})
        return CallToolResult(content=[TextContent(type="text", text=TOOL_TEXT)], is_error=False)

    def start(self) -> None:
        import uvicorn
        from mcp.server.lowlevel import Server

        server = Server("books", on_list_tools=self._list_tools, on_call_tool=self._call_tool)
        config = uvicorn.Config(server.streamable_http_app(), host="127.0.0.1", port=self.port,
                                log_level="error")
        self._service = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._service.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 20
        while not self._service.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert self._service.started, "the stand-in books server did not start"

    def stop(self) -> None:
        self.release.set()
        if self._service is not None:
            self._service.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)


def _chat(tmp_path: Path, name: str, books_url: str, mock_url: str):
    from tests.support import chatdrive

    chat = chatdrive.Chat(
        chat_path=_resolve_chat_binary(),
        books_url=books_url,
        books_token="-".join(["dummy", "entry", "for", "ready"]),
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


def _of_type(raw: list, kind: str) -> list[dict]:
    return [m for m in raw if isinstance(m, dict) and m.get("type") == kind]


def _failed_idles(raw: list) -> list[dict]:
    return [m for m in _of_type(raw, "idle") if m.get("outcome") == "failed"]


def _assert_no_refused_call(raw: list) -> None:
    text = json.dumps(raw)
    assert REFUSED not in text and "No tool named" not in text, text[-3000:]


def _connect_failed_lines(trial: Path) -> list[str]:
    lines = []
    for path in sorted((trial / "data").rglob("*.log")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "mcp connect failed" in line:
                lines.append(line)
    return lines


def _wait_connect_failed(trial: Path, count: int, timeout: float = 60) -> list[str]:
    """The "mcp connect failed" lines once there are ``count`` of them, else
    those there are when ``timeout`` ends. The chat server writes its log on
    its own time: a failed attempt's line may land after the turn it ended."""
    deadline = time.monotonic() + timeout
    lines = _connect_failed_lines(trial)
    while len(lines) < count and time.monotonic() < deadline:
        time.sleep(0.2)
        lines = _connect_failed_lines(trial)
    return lines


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


def test_live_a_late_tool_list_still_reaches_the_first_turn(tmp_path):
    """The books tools arrive well past the pin's 2 s; the first turn waits
    for them and goes to the model with them; the call is answered. A second
    session's first turn, with the books connected, adds no wait."""
    _resolve_chat_binary()
    books = _Books(delay=8.0)
    books.start()
    mock, mock_url = mock_model_mod.start(MODEL_SCRIPT)
    chat = None
    try:
        chat = _chat(tmp_path, "late", books.url, mock_url)
        sid = chat.session("owner", MOCK)
        asked = time.monotonic()
        chat.prompt(sid, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the first turn did not end"
        assert books.lists and books.lists[0]["answered"] is not None, books.lists
        # The tools arrived later than the pin's own wait would have covered.
        assert books.lists[0]["answered"] - asked > 2.5, (books.lists, asked)
        bodies = _requests(mock)
        assert bodies, "the model was not asked"
        assert BOOKS_TOOL in _tool_names(bodies[0]), sorted(_tool_names(bodies[0]))
        assert len(books.calls) == 1 and books.calls[0]["name"] == TOOL, books.calls
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert _failed_idles(raw) == [], _failed_idles(raw)
        assert LINE not in json.dumps(raw)

        # Connected now: another session's first turn asks for no tool list again.
        books.delay = 60.0
        lists = len(books.lists)
        sid2 = chat.session("second", MOCK)
        mock.script.extend(MODEL_SCRIPT)
        start = time.monotonic()
        chat.prompt(sid2, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid2, 120), "the second session's turn did not end"
        assert time.monotonic() - start < WAIT_S, "a connected books server made the turn wait"
        assert len(books.lists) == lists, books.lists
        assert len(books.calls) == 2, books.calls
        assert BOOKS_TOOL in _tool_names(_requests(mock)[-1])
        _assert_no_refused_call(chat.raw_messages(sid2))
    finally:
        _stop(chat, mock, books)


ERROR_SCRIPT = r"""
// Live check: the late first turn shows the one plain line in the
// timeline. Prints one line "READY-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.READY_EXE ?? "" })
  const result: Record<string, unknown> = { ok: false }
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(process.env.READY_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const card = page.locator('[data-kind="session-error-card"]').first()
    await card.waitFor({ timeout: 90000 })
    result.errorText = await card.innerText()
    result.cards = await page.locator('[data-kind="session-error-card"]').count()
    // The person's message shows in the same timeline: wait for it as for the card (a loaded machine
    // draws late; a message that never shows still times out).
    await page.getByText(process.env.READY_ASKED ?? "", { exact: true }).first().waitFor({ timeout: 90000 })
    result.bodyText = await page.evaluate(() => document.body.innerText)
    result.pageerrors = pageerrors
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 3000)
  } finally {
    console.log("READY-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main()
"""


def _run_script(work: Path, script: str, env_extra: dict, timeout: int = 300) -> dict:
    bun = _resolve_bun()
    path = work / "live.ts"
    path.write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env["READY_EXE"] = _chromium_exe()
    env.update(env_extra)
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=timeout, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("READY-RESULT "):] for line in out.splitlines()
             if line.startswith("READY-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def test_live_books_that_never_answer_show_the_plain_line_and_no_model_call(tmp_path):
    """The tool list never comes: after the bound the person's message is in
    the conversation, the turn never reached the model, no tool call was
    refused, and the page shows the one plain line. Once the books answer,
    trying again gets the tools."""
    _resolve_chat_binary()
    _chromium_exe()
    browser_dir = _browser_dir(tmp_path)
    books = _Books(released=False)
    books.start()
    mock, mock_url = mock_model_mod.start(MODEL_SCRIPT)
    chat = None
    asked_text = "How much do our customers owe us in total?"
    try:
        chat = _chat(tmp_path, "never", books.url, mock_url)
        sid = chat.session("owner", MOCK)
        asked = time.monotonic()
        chat.prompt(sid, asked_text)
        assert chat.wait_idle(sid, 180), "the first turn did not end"
        took = time.monotonic() - asked
        assert WAIT_S - 5 <= took <= WAIT_S + 60, took
        assert _requests(mock) == [], "the late turn reached the model"
        assert books.calls == [], books.calls
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert _of_type(raw, "assistant") == [], _of_type(raw, "assistant")
        users = _of_type(raw, "user")
        assert len(users) == 1 and asked_text in json.dumps(users[0]), users
        failed = _failed_idles(raw)
        assert len(failed) == 1, raw
        assert failed[0].get("error", {}).get("type") == LINE_TYPE, failed[0]
        assert failed[0].get("error", {}).get("message") == LINE, failed[0]

        seen = _run_script(browser_dir, ERROR_SCRIPT,
                           {"READY_URL": _session_url(chat, sid), "READY_ASKED": asked_text})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen["cards"] == 1, seen
        assert _norm(seen["errorText"]) == LINE, seen["errorText"]
        assert _norm(seen["bodyText"]).count(LINE) == 1, seen["bodyText"][-2000:]
        assert REFUSED not in seen["bodyText"]

        # The books answer now: trying again is still the session's first turn,
        # it gets the tools and the call is answered.
        books.release.set()
        chat.prompt(sid, "Try again: how much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the second try did not end"
        bodies = _requests(mock)
        assert bodies and BOOKS_TOOL in _tool_names(bodies[0]), [sorted(_tool_names(b)) for b in bodies]
        assert len(books.calls) == 1, books.calls
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert len(_failed_idles(raw)) == 1
    finally:
        _stop(chat, mock, books)


def test_live_books_that_start_after_the_chat_server_are_asked_once_more(tmp_path):
    """Nothing listens at the books address when the chat server starts, so
    its first attempt fails; the books start; the first turn asks once more
    and goes to the model with the tools."""
    _resolve_chat_binary()
    books = _Books(port=_free_port())
    mock, mock_url = mock_model_mod.start(MODEL_SCRIPT)
    chat = None
    try:
        chat = _chat(tmp_path, "after", books.url, mock_url)
        sid = chat.session("owner", MOCK)
        trial = tmp_path / "after"
        assert _wait_connect_failed(trial, 1), "the chat server's first attempt did not fail"
        books.start()
        chat.prompt(sid, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the first turn did not end"
        assert len(books.lists) == 1, books.lists
        bodies = _requests(mock)
        assert bodies and BOOKS_TOOL in _tool_names(bodies[0]), [sorted(_tool_names(b)) for b in bodies]
        assert len(books.calls) == 1, books.calls
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert _failed_idles(raw) == []
    finally:
        _stop(chat, mock, books)


def test_live_no_books_server_ends_the_turn_with_the_plain_line(tmp_path, request):
    """Nothing ever listens at the books address (a closed port): the first turn
    asks once more, fails at once, and ends with the one plain line;
    the model gets no request."""
    _resolve_chat_binary()
    mock, mock_url = mock_model_mod.start([{"text": "first"}, {"text": "second"}])
    chat = None
    try:
        chat = _chat(tmp_path, "none", f"http://127.0.0.1:{closed_port(request)}", mock_url)
        trial = tmp_path / "none"
        asked_text = "How much do our customers owe us in total?"
        sid = chat.session("owner", MOCK)
        # The start's attempt has failed (its line is in the log) before the person asks, so the turn's
        # attempt is the one more, and its line is the next one.
        before = _wait_connect_failed(trial, 1)
        assert before, "the chat server's first attempt did not fail"
        asked = time.monotonic()
        chat.prompt(sid, asked_text)
        assert chat.wait_idle(sid, 120), "the first turn did not end"
        assert time.monotonic() - asked < WAIT_S - 5, "the turn waited for books that nothing answers"
        assert _requests(mock) == [], "the turn reached the model without the books tools"
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert _of_type(raw, "assistant") == [], _of_type(raw, "assistant")
        users = _of_type(raw, "user")
        assert len(users) == 1 and asked_text in json.dumps(users[0]), users
        failed = _failed_idles(raw)
        assert len(failed) == 1, raw
        assert failed[0].get("error", {}).get("type") == LINE_TYPE, failed[0]
        assert failed[0].get("error", {}).get("message") == LINE, failed[0]
        assert json.dumps(raw).count(LINE) == 1, json.dumps(raw)[-3000:]
        # The turn's one more attempt: wait for its line, the next after the
        # start's, which the log may write after the turn ended. No second
        # attempt means no new line, and the wait ends without one.
        lines = _wait_connect_failed(trial, len(before) + 1)
        assert len(lines) > len(before) and len(lines) >= 2, (before, lines)
    finally:
        _stop(chat, mock)
