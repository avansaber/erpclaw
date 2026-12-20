"""The step-limit sentence and the key filter for the provider log.

The books are already safe at the agent step limit: the step-limit
request keeps the tools with the choice off, and the step refuses a tool
call on it before it runs. Some models answer that request with a tool
call and no text; then the person saw no text at all.

One new patch on top, ``23-erpclaw-step-limit.patch``, the same for
every model:

1. A step-limit step that ends without any text from the model ends the
   turn with one fixed plain sentence, "I stopped here because this
   request took too many steps. Nothing more was changed. Please ask
   again in smaller parts.", as an ended turn with a typed error, the
   way patch 22 shows its plain line. A step-limit step with text shows
   its text as today; a turn that never reaches the limit is unchanged.
   The request at the limit (tools kept, choice off) is untouched.

2. The provider error log line (patch 19) keeps the error's type and
   status and drops anything shaped like a key from its text: an
   ``sk-`` value, a ``Bearer`` value, or any other long unbroken run of
   key characters. Character shapes only, never words.

Static checks and the patch's own ``bun`` suite run on a copy of the
pinned source with every patch applied in name order. Live checks need
``ERPCLAW_CHAT_PATH`` (the built program) with an agent step limit
small enough to reach: a stand-in model that answers the step-limit
request with a tool call, one that answers it with text, and a
stand-in model service that answers a provider error whose text holds
made-up keys.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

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
PATCH = PATCHES / "23-erpclaw-step-limit.patch"
PATCH_22 = "22-erpclaw-books-ready.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

MODULE = "packages/core/src/session/runner/erpclaw-step-limit.ts"
RUNNER = "packages/core/src/session/runner/llm.ts"
STEP = "packages/core/src/session/runner/step.ts"
BUN_TEST = "packages/core/test/erpclaw-step-limit.test.ts"
PATCH_FILES = {MODULE, RUNNER, STEP, BUN_TEST}
NEW_FILES = {MODULE, BUN_TEST}
EXPECTED_BUN_PASS = 5

SENTENCE = ("I stopped here because this request took too many steps. "
            "Nothing more was changed. Please ask again in smaller parts.")
SENTENCE_TYPE = "erpclaw.step-limit"

TOOL = "get_metric"
BOOKS_TOOL = f"books_{TOOL}"
TOOL_TEXT = json.dumps({"kind": "read", "action": TOOL, "text": "1.00",
                        "data": {"value": "1.00"}, "amounts": [], "source": None})
READ = {"name": BOOKS_TOOL, "arguments": {"metric": "receivables"}}
LIMIT_TEXT = "Your customers owe 1.00."
MOCK = {"providerID": "mock", "id": "mock-small"}
# The agent step limit of the live trials: small enough to reach at once.
STEPS = 2

# Made-up secrets for the key filter checks. Obvious fakes, never shaped
# like a real provider's key.
FAKE_SK = "sk-test-not-a-real-key-000"
FAKE_BEARER = "test-not-a-real-bearer-000"
FAKE_RUN = "aB3dE5fG7hJ9k" * 4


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

def test_patch_23_comes_after_patch_22_and_the_readme_names_it():
    # After patch 22, not necessarily last: a later patch may follow it.
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH_22 in names, names
    assert names.index(PATCH.name) > names.index(PATCH_22), names
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    assert text.index(PATCH.name) > text.index(PATCH_22)
    line = next(one for one in text.splitlines() if PATCH.name in one)
    assert SENTENCE in line, line
    assert "key" in line, line


def test_patch_changes_only_its_files():
    assert set(_patch_files(PATCH)) == PATCH_FILES, sorted(_patch_files(PATCH))
    text = PATCH.read_text(encoding="utf-8")
    for name in NEW_FILES:
        assert f"--- /dev/null\n+++ b/{name}" in text, f"{name} is not a new file"
    for name in (RUNNER, STEP):
        assert f"--- a/{name}\n+++ b/{name}" in text, name


def test_the_sentence_is_defined_once_and_the_runner_reads_it():
    code = _code(_added_text(PATCH, MODULE))
    assert code.count(SENTENCE) == 1, code
    assert "export const STEP_LIMIT_TEXT" in code
    assert 'export const STEP_LIMIT_TYPE = "erpclaw.step-limit"' in code
    runner = _code(_added_text(PATCH, RUNNER))
    # The runner names neither the sentence nor the type: it reads both
    # from the module, the way patch 22 reads its plain line.
    assert SENTENCE not in runner
    assert SENTENCE_TYPE not in runner
    assert "ErpclawStepLimit.STEP_LIMIT_TEXT" in runner
    assert "ErpclawStepLimit.STEP_LIMIT_TYPE" in runner
    step = _code(_added_text(PATCH, STEP))
    assert SENTENCE not in step and SENTENCE_TYPE not in step


def test_the_request_at_the_limit_is_untouched():
    added = _added_text(PATCH)
    # The tools and the choice on the step-limit request stay exactly as
    # opencode sends them: no added line names them or the prompt.
    assert "MAX_STEPS_PROMPT" not in added
    assert "toolChoice" not in added
    assert "none" not in added.lower()
    step = _code(_added_text(PATCH, STEP))
    # The step reports whether the answer held text, and the log line is
    # the one place that filters keys.
    assert "hasText" in step
    assert step.count("ErpclawStepLimit.withoutKeys") == 1, step


def test_the_patch_is_the_same_for_every_model_and_reads_no_words():
    added = _added_text(PATCH).lower()
    for name in ("haiku", "sonnet", "gemma", "qwen", "claude", "anthropic",
                 "openrouter", "ollama", "gemini", "gpt"):
        assert name not in added, name
    code = _code(_added_text(PATCH, MODULE))
    # Rule 6: the filter matches exactly the three key shapes,
    # with nothing else that reads text.
    shapes = re.findall(r"/[^/\n]+/[a-z]*", code)
    assert sorted(shapes) == sorted(["/sk-[^\\s]*/g", "/Bearer[ \\t]+[^\\s]+/g",
                                     "/[A-Za-z0-9_\\-.+=]{32,}/g"]), shapes
    for marker in (".includes(", ".match(", ".test(", ".search(", ".indexOf(",
                   "RegExp("):
        assert marker not in code, marker
    assert code.count(".replace(") == 3, code
    for name in (RUNNER, STEP):
        other = _code(_added_text(PATCH, name))
        for marker in (".includes(", ".match(", ".test(", ".search(", "RegExp("):
            assert marker not in other, (name, marker)


# ---------------------------------------------------------------------------
# The patched source and the patch's own bun suite
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-limit") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, [p.name for p in patches]
    assert patches.index(PATCH) > patches.index(PATCHES / PATCH_22)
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


def test_patch_23_applies_on_top_of_patch_19_and_patch_22(patched_tree):
    assert (patched_tree / MODULE).is_file()
    assert (patched_tree / BUN_TEST).is_file()
    # Patch 22's lines in the runner are kept.
    runner = (patched_tree / RUNNER).read_text(encoding="utf-8")
    assert 'if (books === "late") return yield* booksNotReady()' in runner
    assert 'if (books === "failed") return yield* booksNotReady()' in runner
    assert "ErpclawBooksReady.BOOKS_NOT_READY_TEXT" in runner
    # Patch 19's log block is kept, with the filter on its text.
    step = (patched_tree / STEP).read_text(encoding="utf-8")
    assert 'yield* Effect.logWarning("model provider error", {' in step
    assert "text: ErpclawStepLimit.withoutKeys(llmError.message)," in step
    assert "text: llmError.message," not in step
    # The request at the limit is opencode's own, unchanged.
    assert 'toolChoice: stepLimitReached ? "none" : undefined,' in runner
    assert "MAX_STEPS_PROMPT" in runner


def test_the_turn_ends_the_textless_step_limit_step_with_the_sentence(patched_tree):
    runner = (patched_tree / RUNNER).read_text(encoding="utf-8")
    handler = runner[runner.index("Completed: Effect.fnUntraced"):]
    handler = handler[:handler.index("// The Session is about to go idle")]
    # Only a normally ended step-limit step without text ends with the
    # sentence: a step that never reaches the limit never matches.
    assert "if (stepLimitReached && !outcome.needsContinuation && outcome.hasText !== true)" in handler
    assert "type: ErpclawStepLimit.STEP_LIMIT_TYPE," in handler
    assert "message: ErpclawStepLimit.STEP_LIMIT_TEXT," in handler
    assert "new StepFailedError({" in handler
    assert SENTENCE not in runner
    # The step reports whether the answer held text on its completion.
    step = (patched_tree / STEP).read_text(encoding="utf-8")
    assert "readonly hasText?: boolean" in step
    assert 'if (event.type === "text-delta" && event.text !== "") stepText = true' in step
    assert 'if (event.type === "text-end" && event.text !== "") stepText = true' in step
    assert "return completedStep(needsContinuation)" in step


def test_bun_the_sentence_and_the_filter(patched_tree):
    _link_modules(patched_tree)
    bun = _resolve_bun()
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "test", "test/erpclaw-step-limit.test.ts"],
                       cwd=patched_tree / "packages" / "core", env=env,
                       capture_output=True, text=True, timeout=600)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, out[-4000:]
    assert re.search(rf"\b{EXPECTED_BUN_PASS} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


# ---------------------------------------------------------------------------
# Live: the built chat program with a stand-in books MCP server
# ---------------------------------------------------------------------------

class _Books:
    """A stand-in books MCP server with one read tool.

    Each tool list and each tool call records what it was asked.
    """

    def __init__(self):
        self.lists: list[dict] = []
        self.calls: list[dict] = []
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{self.port}"
        self._service = None
        self._thread = None

    async def _list_tools(self, ctx, params):
        from mcp.types import ListToolsResult, Tool

        self.lists.append({"asked": time.monotonic()})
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
        if self._service is not None:
            self._service.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)


def _chat(tmp_path: Path, name: str, books_url: str, mock_url: str):
    from tests.support import chatdrive

    cfg = S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url)
    cfg["agents"]["erpclaw"]["steps"] = STEPS
    chat = chatdrive.Chat(
        chat_path=_resolve_chat_binary(),
        books_url=books_url,
        books_token="-".join(["dummy", "entry", "for", "limit"]),
        books_today=LIVE_TODAY,
        trial_dir=str(tmp_path / name),
        settings=cfg,
        keep_keys=(),
    )
    chat.start()
    return chat


def _requests(mock) -> list:
    with mock.lock:
        return list(mock.requests)


def _of_type(raw: list, kind: str) -> list[dict]:
    return [m for m in raw if isinstance(m, dict) and m.get("type") == kind]


def _failed_idles(raw: list) -> list[dict]:
    return [m for m in _of_type(raw, "idle") if m.get("outcome") == "failed"]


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


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _provider_error_lines(trial: Path) -> list[str]:
    out = []
    for path in sorted((trial / "data").rglob("*.log")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "model provider error" in line:
                out.append(line)
    return out


ERROR_SCRIPT = r"""
// Live check: the failed turn shows the one plain sentence in the
// timeline's error card, and the person's message is in the conversation.
// Prints one line "LIMIT-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.LIMIT_EXE ?? "" })
  const result: Record<string, unknown> = { ok: false }
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(process.env.LIMIT_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const card = page.locator('[data-kind="session-error-card"]').first()
    await card.waitFor({ timeout: 90000 })
    result.errorText = await card.innerText()
    result.cards = await page.locator('[data-kind="session-error-card"]').count()
    await page.getByText(process.env.LIMIT_ASKED ?? "", { exact: true }).first().waitFor({ timeout: 30000 })
    result.bodyText = await page.evaluate(() => document.body.innerText)
    result.pageerrors = pageerrors
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 3000)
  } finally {
    console.log("LIMIT-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main()
"""

TEXT_SCRIPT = r"""
// Live check: the turn's text shows and no error card does.
// Prints one line "LIMIT-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.LIMIT_EXE ?? "" })
  const result: Record<string, unknown> = { ok: false }
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(process.env.LIMIT_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    await page.getByText(process.env.LIMIT_TEXT ?? "", { exact: false }).first().waitFor({ timeout: 90000 })
    result.cards = await page.locator('[data-kind="session-error-card"]').count()
    result.bodyText = await page.evaluate(() => document.body.innerText)
    result.pageerrors = pageerrors
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 3000)
  } finally {
    console.log("LIMIT-RESULT " + JSON.stringify(result))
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
    env["LIMIT_EXE"] = _chromium_exe()
    env.update(env_extra)
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=timeout, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("LIMIT-RESULT "):] for line in out.splitlines()
             if line.startswith("LIMIT-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_tool_call_at_the_limit_shows_the_sentence_once(tmp_path):
    """The stand-in answers the step-limit request with a tool call: the
    call runs nowhere, no card is made, the turn ends, and the page shows
    the one plain sentence once."""
    _resolve_chat_binary()
    _chromium_exe()
    books = _Books()
    books.start()
    mock, mock_url = mock_model_mod.start([{"call": READ}, {"call": READ}])
    chat = None
    asked_text = "How much do our customers owe us in total?"
    try:
        chat = _chat(tmp_path, "toolcall", books.url, mock_url)
        sid = chat.session("owner", MOCK)
        chat.prompt(sid, asked_text)
        assert chat.wait_idle(sid, 120), "the turn did not end"
        bodies = _requests(mock)
        assert len(bodies) == STEPS, len(bodies)
        assert bodies[0].get("tool_choice") != "none", bodies[0].get("tool_choice")
        assert bodies[1].get("tool_choice") == "none", bodies[1].get("tool_choice")
        assert bodies[1].get("tools"), "the request at the limit keeps the tool list"
        # The refused call ran nowhere: the books heard the first call only.
        assert books.calls == [{"name": TOOL, "arguments": READ["arguments"]}], books.calls
        assert chat.forms() == [], "a card was made"
        raw = chat.raw_messages(sid)
        users = _of_type(raw, "user")
        assert len(users) == 1 and asked_text in json.dumps(users[0]), users
        assert _of_type(raw, "assistant"), "the turn left no assistant message"
        failed = _failed_idles(raw)
        assert len(failed) == 1, raw
        assert failed[0].get("error", {}).get("type") == SENTENCE_TYPE, failed[0]
        assert failed[0].get("error", {}).get("message") == SENTENCE, failed[0]
        assert json.dumps(raw).count(SENTENCE) == 1, json.dumps(raw)[-3000:]
        parts = chat.messages(sid)
        texts = [p["text"] for p in parts if p["type"] == "text" and p["text"].strip()]
        assert texts == [], texts
        tools = [p for p in parts if p["type"] == "tool"]
        assert [p["state"].get("status") for p in tools] == ["completed", "error"], tools

        seen = _run_script(_browser_dir(tmp_path), ERROR_SCRIPT,
                           {"LIMIT_URL": _session_url(chat, sid), "LIMIT_ASKED": asked_text})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen["cards"] == 1, seen
        assert _norm(seen["errorText"]) == SENTENCE, seen["errorText"]
        assert _norm(seen["bodyText"]).count(SENTENCE) == 1, seen["bodyText"][-2000:]
    finally:
        _stop(chat, mock, books)


def test_live_text_at_the_limit_shows_without_the_sentence(tmp_path):
    """The stand-in answers the step-limit request with text: its text
    shows as today, and the sentence does not."""
    _resolve_chat_binary()
    _chromium_exe()
    books = _Books()
    books.start()
    mock, mock_url = mock_model_mod.start([{"call": READ}, {"text": LIMIT_TEXT}])
    chat = None
    try:
        chat = _chat(tmp_path, "withtext", books.url, mock_url)
        sid = chat.session("owner", MOCK)
        chat.prompt(sid, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the turn did not end"
        bodies = _requests(mock)
        assert len(bodies) == STEPS, len(bodies)
        assert bodies[1].get("tool_choice") == "none", bodies[1].get("tool_choice")
        assert bodies[1].get("tools"), "the request at the limit keeps the tool list"
        assert books.calls == [{"name": TOOL, "arguments": READ["arguments"]}], books.calls
        raw = chat.raw_messages(sid)
        assert _failed_idles(raw) == [], _failed_idles(raw)
        assert SENTENCE not in json.dumps(raw)
        parts = chat.messages(sid)
        texts = [p["text"] for p in parts if p["type"] == "text" and p["text"].strip()]
        assert texts == [LIMIT_TEXT], texts

        seen = _run_script(_browser_dir(tmp_path), TEXT_SCRIPT,
                           {"LIMIT_URL": _session_url(chat, sid), "LIMIT_TEXT": LIMIT_TEXT})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen["cards"] == 0, seen
        assert LIMIT_TEXT in _norm(seen["bodyText"]), seen["bodyText"][-2000:]
        assert SENTENCE not in seen["bodyText"], seen["bodyText"][-2000:]
    finally:
        _stop(chat, mock, books)


KEY_RAW = (f"The key {FAKE_SK} was rejected for Bearer {FAKE_BEARER} "
           f"(ref {FAKE_RUN}); check the key and try again.")


class _KeyErrorModel(ThreadingHTTPServer):
    """A stand-in model service that answers a provider error whose text
    holds made-up keys."""

    daemon_threads = True

    def __init__(self):
        self.calls = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length:
                    self.rfile.read(length)
                outer.calls += 1
                body = json.dumps({"error": {"message": KEY_RAW,
                                             "type": "invalid_request_error"}}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}/"
        threading.Thread(target=self.serve_forever, daemon=True).start()


def test_live_provider_error_log_has_type_and_status_without_the_key(tmp_path):
    """A provider error whose text holds made-up keys: the server log
    line keeps the error's type and status, and not the keys."""
    _resolve_chat_binary()
    books = _Books()
    books.start()
    model = _KeyErrorModel()
    chat = None
    try:
        chat = _chat(tmp_path, "keyerror", books.url, model.url)
        sid = chat.session("owner", MOCK)
        chat.prompt(sid, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the turn did not end"
        assert model.calls == 1, "the error was tried again"
        raw = chat.raw_messages(sid)
        failed = _failed_idles(raw)
        assert len(failed) == 1, raw
        assert failed[0].get("error", {}).get("type") == "provider.invalid-request", failed[0]
        assert failed[0].get("error", {}).get("status") == 400, failed[0]
        logs = sorted((tmp_path / "keyerror" / "data").rglob("*.log"))
        assert logs, "the chat server wrote no log file"
        deadline = time.monotonic() + 30
        lines = _provider_error_lines(tmp_path / "keyerror")
        while not lines and time.monotonic() < deadline:
            time.sleep(0.5)
            lines = _provider_error_lines(tmp_path / "keyerror")
        assert lines, "no log line holds the provider error"
        assert "status=400" in lines[0], lines[0]
        assert "provider.invalid-request" in lines[0], lines[0]
        for line in lines:
            for secret in (FAKE_SK, FAKE_BEARER, FAKE_RUN):
                assert secret not in line, line
    finally:
        _stop(chat, model, books)
