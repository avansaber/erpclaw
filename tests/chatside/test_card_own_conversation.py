"""A conversation shows only its own books cards.

The books server asks for a card's form on the connection's own stream, so the form does not say which conversation
asked. The chat kept every such form under one shared session, and the page showed the first of them in each
conversation: with two conversations that each wait for a card, both showed the older card, and a Yes in the second
conversation saved the request of the first. Patch 53 puts on each form the conversation whose open call made it (the
open call of the books that holds no form yet), and the page and the terminal show a form only in that conversation.
A form whose conversation the chat cannot tell (a books call of another conversation is open at that moment, one that
holds no card yet) shows on the page "Waiting for your OK" only, and the conversations it may belong to say so in one
line.

The live cases play two conversations, each with a request for a card, through the built chat program, the scripted
model and made-up books in one SQLite file. The page is driven in Chromium: the second conversation shows its own
card, and a Yes, a No or a change there acts on that card only; the first conversation still shows its own card.
After each answer the test reads the books: exactly the request of that conversation is saved. One more live case
plays a card of no known conversation with a stand-in books server, and the bun cases run the suites of the patch.
The live cases need ``ERPCLAW_CHAT_PATH`` (the built program), Chromium and the pinned source with its packages
installed (for Playwright).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import (  # noqa: E402
    _books_cookies,
    _browser_dir,
    _chromium_exe,
    _resolve_bun,
    _resolve_chat_binary,
    _session_url,
)

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "53-erpclaw-card-own-conversation.patch"
README = PATCHES / "README.md"
OWNER = "packages/core/src/mcp/erpclaw-form-owner.ts"
PAGE = "packages/app/src/session/requests/erpclaw-card-owner.ts"
TERMINAL = "packages/tui/src/routes/session/erpclaw-card-owner.ts"

TODAY = "2026-11-15"
FIRST = "Bramblewick Tools"
SECOND = "Quillon Fabrics"


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def test_the_patch_writes_the_conversation_on_the_form_and_the_readme_names_it():
    files = _patch_files(PATCH)
    for name in (OWNER, PAGE, TERMINAL, "packages/core/src/mcp/index.ts",
                 "packages/app/src/session/requests/model.ts", "packages/tui/src/routes/session/index.tsx",
                 "packages/tui/src/mini/stream-v2.transport.ts"):
        assert name in files, name
    text = PATCH.read_text(encoding="utf-8")
    # The line is written once in the page and once in the terminal, the same.
    assert text.count("A card for your OK is on the page") == 2
    added = "\n".join(line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    # The forms stay under the shared session: every reader of that list keeps them.
    assert "GLOBAL_ELICITATION_SESSION_ID" not in added
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("only in the conversation", "Waiting for your OK", "one line"):
        assert words in line, words


class _Books:
    """The books server on made-up books in one SQLite file, marked so that the chat needs no consent card."""

    def __init__(self, folder: Path):
        from test_theme_contrast import _FileBooks

        self.folder = folder
        self.file = _FileBooks(folder)
        self.server = None
        self.url = ""

    def start(self) -> str:
        from erpclaw_core.db import EVAL_MARK, mark_demo
        from tests.support import chatcheck

        url = self.file.setup()
        mark_demo(self.file.engine, EVAL_MARK)
        state = self.folder / "books-state"
        state.mkdir()
        env = dict(os.environ)
        env.update(ERPCLAW_DATABASE_URL=url, ERPCLAW_BOOKS_STATE_DIR=str(state), ERPCLAW_MAIL_DIR=str(self.folder),
                   TZ="UTC")
        for name in ("ERPCLAW_TODAY", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_TOKEN",
                     "ERPCLAW_MIGRATION_URL"):
            env.pop(name, None)
        self.server, _drain, self.url = chatcheck.start_books_server(env)
        return self.file.token

    def code(self) -> str:
        return self.file.code("owner")

    def customers(self) -> set[str]:
        from sqlalchemy import select

        from erpclaw_core.models import party

        with self.file.engine.connect() as conn:
            rows = conn.execute(select(party.c.name).where(party.c.kind == "customer")).all()
        return {row[0] for row in rows} & {FIRST, SECOND}

    def stop(self) -> None:
        from tests.support import chatcheck

        if self.server is not None:
            chatcheck.stop_process(self.server)
        self.file.close()


BROWSER_SCRIPT = r"""
// Plays steps on the chat page and prints "OWN-RESULT {...}". Reads env OWN_EXE, OWN_STEPS (a JSON list),
// OWN_COOKIES (a file with cookies to start with, or empty).
import { chromium } from "@playwright/test"
import { readFileSync } from "node:fs"

const exe = process.env.OWN_EXE ?? ""
const steps = JSON.parse(process.env.OWN_STEPS ?? "[]")
const cookieFile = process.env.OWN_COOKIES ?? ""
const CARD = '[data-component="erpclaw-books-card"]'
const seen: Record<string, unknown>[] = []

async function cardTexts(page: any): Promise<string[]> {
  return page.evaluate((selector: string) =>
    Array.from(document.querySelectorAll(selector)).map((node) => ((node as HTMLElement).innerText ?? "").slice(0, 3000)),
    CARD,
  )
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 900 } })
    if (cookieFile) await context.addCookies(JSON.parse(readFileSync(cookieFile, "utf8")))
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: unknown) => pageerrors.push(String(error).slice(0, 500)))
    for (const step of steps) {
      if (step.do === "open") {
        await page.goto(step.url, { waitUntil: "domcontentloaded", timeout: 60000 })
        await page.locator('[data-component="composer-editor"], ' + CARD).first().waitFor({ timeout: 90000 })
      } else if (step.do === "signin") {
        const form = page.locator('form[aria-label="Sign in to books"]')
        await form.waitFor({ timeout: 90000 })
        await form.locator('input[name="name"]').fill(step.name)
        await form.locator('input[name="code"]').fill(step.code)
        await form.locator('button[type="submit"]').click()
        await form.waitFor({ state: "detached", timeout: 30000 })
      } else if (step.do === "card") {
        // The card of this conversation, with its buttons; after a moment no card of another request is there.
        const card = page.locator(CARD, { hasText: step.has })
        const shown = await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 45000 }).then(() => true, () => false)
        if (!shown) throw new Error(`the card of ${step.has} does not show here; the page shows: ${JSON.stringify(await cardTexts(page))}`)
        await page.waitForTimeout(1500)
        const texts = await cardTexts(page)
        seen.push({ step: "card", has: step.has, texts })
        if (texts.some((text) => text.includes(step.not))) throw new Error(`a card of ${step.not} shows here: ${JSON.stringify(texts)}`)
      } else if (step.do === "answer") {
        const card = page.locator(CARD, { hasText: step.has })
        if (step.button === "change") {
          await card.locator('[data-slot="books-card-change-open"]').click({ timeout: 10000 })
          await card.locator('[data-slot="books-card-note"]').fill(step.note ?? "", { timeout: 10000 })
          await card.locator('[data-slot="books-card-change-send"]').click({ timeout: 10000 })
        } else {
          await card.locator(`[data-slot="books-card-${step.button}"]`).click({ timeout: 10000 })
        }
        const words = { yes: "You said yes", no: "You said no", change: "asked for a change" }[step.button as string]
        await card.locator('[data-slot="books-card-state"]', { hasText: words }).waitFor({ timeout: 30000 })
        seen.push({ step: "answer", has: step.has, button: step.button })
      } else if (step.do === "nocard") {
        await page.waitForTimeout(step.wait ?? 5000)
        const texts = await cardTexts(page)
        seen.push({ step: "nocard", texts })
        if (texts.some((text) => text.includes(step.not))) throw new Error(`a card of ${step.not} shows here: ${JSON.stringify(texts)}`)
      } else if (step.do === "line") {
        // The line about a card of no known conversation: shown here with its words, or not shown; no card here.
        const line = page.locator('[data-component="erpclaw-card-elsewhere"]')
        if (step.shown) await line.first().waitFor({ timeout: 45000 }).catch(() => undefined)
        await page.waitForTimeout(step.wait ?? 3000)
        const texts = (await line.allInnerTexts()).map((text: string) => text.trim())
        const cards = await cardTexts(page)
        seen.push({ step: "line", texts, cards })
        if (cards.length) throw new Error(`a card shows here: ${JSON.stringify(cards)}`)
        const want = step.shown ? [step.text] : []
        if (JSON.stringify(texts) !== JSON.stringify(want)) throw new Error(`the line here is ${JSON.stringify(texts)}`)
      } else {
        throw new Error(`unknown step: ${step.do}`)
      }
    }
    console.log("OWN-RESULT " + JSON.stringify({ ok: true, pageerrors, seen }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("OWN-RESULT " + JSON.stringify({ ok: false, seen, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _play(work: Path, steps: list[dict], cookies: list[dict] | None) -> dict:
    script = work / "own.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["OWN_EXE"] = _chromium_exe()
    env["OWN_STEPS"] = json.dumps(steps)
    env["OWN_COOKIES"] = ""
    if cookies:
        # The session cookies go in a file of the test's own folder, never in the output.
        cookie_file = work / "cookies.json"
        cookie_file.write_text(json.dumps(cookies), encoding="utf-8")
        env["OWN_COOKIES"] = str(cookie_file)
    r = subprocess.run([_resolve_bun(), "own.ts"], cwd=work, capture_output=True, text=True, timeout=400, env=env)
    (work / "cookies.json").unlink(missing_ok=True)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("OWN-RESULT "):] for line in out.splitlines() if line.startswith("OWN-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the page check stopped: {data.get('error')}\nseen: {json.dumps(data.get('seen'))[:3000]}"
    assert data["pageerrors"] == [], data["pageerrors"]
    return data


class _World:
    def __init__(self, tmp_path: Path, script: list[dict]):
        from tests.support import chatdrive

        self.tmp = tmp_path
        self.books = _Books(tmp_path)
        self.mock = self.mock_url = None
        self.chat = None
        token = self.books.start()
        self.mock, self.mock_url = mock_model_mod.start(script)
        # The chat's one-origin proxy reaches the books at this address.
        os.environ["ERPCLAW_BOOKS_URL"] = self.books.url
        self.chat = chatdrive.Chat(
            chat_path=_resolve_chat_binary(), books_url=self.books.url, books_token=token, books_today=TODAY,
            trial_dir=str(tmp_path / "trial"),
            settings=S.render(books_url=self.books.url, model="mock/mock-small", mock_url=self.mock_url),
            keep_keys=())
        self.chat.start()
        self.work = _browser_dir(tmp_path)

    def session(self, label: str) -> str:
        # The driver keeps one conversation per label: each label opens a conversation of its own.
        return self.chat.session(label, {"providerID": "mock", "id": "mock-small"})

    def ask(self, sid: str, name: str, seen: set) -> str:
        from tests.support import chatcheck

        self.chat.prompt(sid, f"Please add the customer {name}.")
        form = chatcheck.wait_for_form(self.chat, seen, 120)
        assert form, f"no card came for {name}"
        seen.add(form["id"])
        return form["id"]

    def cookies(self) -> list[dict]:
        return _books_cookies(self.chat._base_url, "owner", self.books.code())

    def page(self, sid: str) -> str:
        return _session_url(self.chat, sid)

    def close(self) -> None:
        os.environ.pop("ERPCLAW_BOOKS_URL", None)
        if self.chat is not None:
            try:
                self.chat.stop()
            except Exception:
                pass
        if self.mock is not None:
            self.mock.shutdown()
            self.mock.server_close()
        self.books.stop()


def _adds(*names: str) -> list[dict]:
    return [{"call": {"name": "books_add_customer", "arguments": {"name": name}}} for name in names] \
        + [{"text": "Done."}, {"text": "Done."}]


def _wait_customers(books: _Books, want: set[str], timeout: float = 30) -> set[str]:
    deadline = time.time() + timeout
    got = books.customers()
    while got != want and time.time() < deadline:
        time.sleep(0.5)
        got = books.customers()
    return got


@pytest.mark.parametrize("sign_in", ["before the first card", "after the first card"])
def test_live_a_yes_in_the_second_conversation_saves_its_own_request(tmp_path, sign_in):
    world = None
    try:
        world = _World(tmp_path, _adds(FIRST, SECOND))
        first, second = world.session("first"), world.session("second")
        seen: set = set()
        cookies = world.cookies() if sign_in == "before the first card" else None
        world.ask(first, FIRST, seen)
        steps: list[dict] = []
        if cookies is None:
            # The person opens the first conversation and signs in on its card.
            steps += [{"do": "open", "url": world.page(first)},
                      {"do": "signin", "name": "owner", "code": world.books.code()},
                      {"do": "card", "has": FIRST, "not": SECOND}]
        world.ask(second, SECOND, seen)
        steps += [{"do": "open", "url": world.page(second)},
                  {"do": "card", "has": SECOND, "not": FIRST},
                  {"do": "answer", "has": SECOND, "button": "yes"}]
        _play(world.work, steps, cookies)
        assert world.chat.wait_idle(second, 120), "the second conversation did not go on after its Yes"
        assert _wait_customers(world.books, {SECOND}) == {SECOND}

        # The first conversation still waits, and shows its own card; its Yes saves its own request.
        _play(world.work, [{"do": "open", "url": world.page(first)},
                           {"do": "card", "has": FIRST, "not": SECOND},
                           {"do": "answer", "has": FIRST, "button": "yes"}], world.cookies())
        assert world.chat.wait_idle(first, 120), "the first conversation did not go on after its Yes"
        assert _wait_customers(world.books, {FIRST, SECOND}) == {FIRST, SECOND}
    finally:
        if world is not None:
            world.close()


def test_live_a_no_in_the_second_conversation_ends_its_own_card_only(tmp_path):
    world = None
    try:
        world = _World(tmp_path, _adds(FIRST, SECOND))
        first, second = world.session("first"), world.session("second")
        seen: set = set()
        world.ask(first, FIRST, seen)
        world.ask(second, SECOND, seen)
        _play(world.work, [{"do": "open", "url": world.page(second)},
                           {"do": "card", "has": SECOND, "not": FIRST},
                           {"do": "answer", "has": SECOND, "button": "no"}], world.cookies())
        assert world.chat.wait_idle(second, 120), "the second conversation did not go on after its No"
        time.sleep(2)
        assert world.books.customers() == set()

        _play(world.work, [{"do": "open", "url": world.page(first)},
                           {"do": "card", "has": FIRST, "not": SECOND},
                           {"do": "answer", "has": FIRST, "button": "yes"}], world.cookies())
        assert world.chat.wait_idle(first, 120), "the first conversation did not go on after its Yes"
        assert _wait_customers(world.books, {FIRST}) == {FIRST}
    finally:
        if world is not None:
            world.close()


def test_live_a_change_in_the_second_conversation_ends_its_own_card_only(tmp_path):
    world = None
    try:
        world = _World(tmp_path, _adds(FIRST, SECOND))
        first, second = world.session("first"), world.session("second")
        seen: set = set()
        world.ask(first, FIRST, seen)
        world.ask(second, SECOND, seen)
        _play(world.work, [{"do": "open", "url": world.page(second)},
                           {"do": "card", "has": SECOND, "not": FIRST},
                           {"do": "answer", "has": SECOND, "button": "change",
                            "note": "Write the name with a capital F."}], world.cookies())
        assert world.chat.wait_idle(second, 120), "the second conversation did not go on after its change"
        time.sleep(2)
        assert world.books.customers() == set()

        _play(world.work, [{"do": "open", "url": world.page(first)},
                           {"do": "card", "has": FIRST, "not": SECOND},
                           {"do": "answer", "has": FIRST, "button": "yes"}], world.cookies())
        assert world.chat.wait_idle(first, 120), "the first conversation did not go on after its Yes"
        assert _wait_customers(world.books, {FIRST}) == {FIRST}
    finally:
        if world is not None:
            world.close()


def test_live_after_a_restart_of_the_chat_server_the_new_card_shows_in_its_own_conversation_only(tmp_path):
    world = None
    try:
        world = _World(tmp_path, _adds(FIRST, SECOND))
        first, second = world.session("first"), world.session("second")
        seen: set = set()
        world.ask(first, FIRST, seen)
        world.chat.stop()
        world.chat.start()
        world.ask(second, SECOND, seen)
        _play(world.work, [{"do": "open", "url": world.page(first)},
                           {"do": "nocard", "not": SECOND, "wait": 8000},
                           {"do": "open", "url": world.page(second)},
                           {"do": "card", "has": SECOND, "not": FIRST},
                           {"do": "answer", "has": SECOND, "button": "yes"}], world.cookies())
        assert world.chat.wait_idle(second, 120), "the second conversation did not go on after its Yes"
        assert _wait_customers(world.books, {SECOND}) == {SECOND}
        time.sleep(2)
        assert world.books.customers() == {SECOND}
    finally:
        if world is not None:
            world.close()


# ---------------------------------------------------------------------------
# Live: a card of no known conversation. A stand-in books server holds each call of its one tool open; when calls of
# two conversations are open at once, it asks for one card's form on the connection's own stream, as the books
# server does. The chat cannot tell which of the two asked: the form names both, neither conversation shows a card,
# both show the line, and a third conversation shows nothing.
# ---------------------------------------------------------------------------

HOLD = "hold"
CARD_ELSEWHERE_LINE = ('A card for your OK is on the page "Waiting for your OK". This chat cannot tell which '
                       'conversation it belongs to, so it shows it there only.')


def _free_port() -> int:
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _HoldingBooks:
    def __init__(self):
        import threading

        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.calls = 0
        self.asked = threading.Event()
        self.released = threading.Event()
        self._service = None
        self._thread = None

    async def _list_tools(self, ctx, params):
        from mcp.types import ListToolsResult, Tool

        return ListToolsResult(tools=[Tool(name=HOLD, title="Hold", description="Hold the call open.",
                                           input_schema={"type": "object", "properties": {}})])

    async def _call_tool(self, ctx, params):
        import asyncio

        from mcp.server.elicitation import elicit_url
        from mcp.types import CallToolResult, TextContent

        import consent_stand_in

        if consent_stand_in.is_check(params):
            return consent_stand_in.live_result()
        self.calls += 1
        if self.calls == 2:
            # No tie to the call that asks: the form comes on the connection's own stream.
            asyncio.ensure_future(elicit_url(ctx.session, message="Add the customer. Open the page to answer.",
                                             url=f"{self.url}/a/held", elicitation_id="held-card"))
            self.asked.set()
        while not self.released.is_set():
            await asyncio.sleep(0.1)
        return CallToolResult(content=[TextContent(type="text", text="held")], is_error=False)

    def start(self) -> None:
        import threading

        import uvicorn
        from mcp.server.lowlevel import Server

        server = Server("books", on_list_tools=self._list_tools, on_call_tool=self._call_tool)
        config = uvicorn.Config(server.streamable_http_app(), host="127.0.0.1", port=self.port, log_level="error")
        self._service = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._service.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 20
        while not self._service.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert self._service.started, "the stand-in books server did not start"

    def stop(self) -> None:
        self.released.set()
        if self._service is not None:
            self._service.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)


def _held_forms(chat) -> list[dict]:
    status, data = chat._request("GET", "/api/form", timeout=15, sid=None)
    assert status == 200, status
    items = data.get("data") if isinstance(data, dict) else data
    return [form for form in items or [] if isinstance(form, dict)
            and (form.get("metadata") or {}).get("kind") == "mcp-elicitation"]


def test_live_a_card_of_no_known_conversation_shows_in_neither_and_both_say_so_in_one_line(tmp_path):
    from tests.support import chatdrive

    books = _HoldingBooks()
    books.start()
    script = [{"call": {"name": f"books_{HOLD}", "arguments": {}}},
              {"call": {"name": f"books_{HOLD}", "arguments": {}}},
              {"text": "Done."}, {"text": "Done."}]
    mock, mock_url = mock_model_mod.start(script)
    os.environ["ERPCLAW_BOOKS_URL"] = books.url
    chat = None
    try:
        chat = chatdrive.Chat(
            chat_path=_resolve_chat_binary(), books_url=books.url,
            books_token="-".join(["dummy", "entry", "for", "held"]), books_today=TODAY,
            trial_dir=str(tmp_path / "trial"),
            settings=S.render(books_url=books.url, model="mock/mock-small", mock_url=mock_url), keep_keys=())
        chat.start()
        model = {"providerID": "mock", "id": "mock-small"}
        first = chat.session("first", model)
        second = chat.session("second", model)
        third = chat.session("third", model)
        chat.prompt(first, "Please add a customer.")
        deadline = time.time() + 60
        while books.calls < 1 and time.time() < deadline:
            time.sleep(0.2)
        assert books.calls == 1, "the first conversation's call did not come"
        chat.prompt(second, "Please add a customer.")
        assert books.asked.wait(60), "the second conversation's call did not come"
        deadline = time.time() + 30
        forms = _held_forms(chat)
        while not forms and time.time() < deadline:
            time.sleep(0.5)
            forms = _held_forms(chat)
        assert len(forms) == 1, forms
        meta = forms[0]["metadata"]
        assert forms[0].get("sessionID") == "global"
        assert "erpclawSessionID" not in meta, meta
        assert sorted(meta.get("erpclawSessionIDs") or []) == sorted([first, second]), meta

        _play(_browser_dir(tmp_path), [
            {"do": "open", "url": _session_url(chat, first)},
            {"do": "line", "shown": True, "text": CARD_ELSEWHERE_LINE},
            {"do": "open", "url": _session_url(chat, second)},
            {"do": "line", "shown": True, "text": CARD_ELSEWHERE_LINE},
            {"do": "open", "url": _session_url(chat, third)},
            {"do": "line", "shown": False},
        ], None)
    finally:
        books.released.set()
        os.environ.pop("ERPCLAW_BOOKS_URL", None)
        if chat is not None:
            try:
                chat.stop()
            except Exception:
                pass
        mock.shutdown()
        mock.server_close()
        books.stop()


# ---------------------------------------------------------------------------
# Bun: the suites of the patch, in a copy of the pinned source with every patch: the chat server writes the
# conversation of the open call on each form; the page and the full-screen chat keep a conversation's own cards and
# say in one line where a card of no known conversation is.
# ---------------------------------------------------------------------------

CORE_CASES = (
    "the keys are the ones the page and the full-screen chat read",
    "a form during one open call carries that call's conversation",
    "a second conversation's form goes to it while the first still waits on its own card",
    "the first conversation's next form after its card settled is its own again",
    "two calls of two conversations with no card yet: no owner, both may be it",
    "two calls of one conversation: that conversation",
    "a call with no conversation makes the form one of no known conversation",
    "an ended call owns no form, and the calls of another server do not count",
)
PAGE_CASES = (
    "the page and the full-screen chat read the keys that the chat server writes, with one line",
    "each conversation shows its own card, the older one first, and no card of another conversation",
    "a card of no known conversation shows in none, and each conversation it may belong to says where it is",
    "a form with neither key shows in no conversation; forms of other kinds are not cards",
)
TERMINAL_CASES = (
    "each conversation keeps its own cards, the older one first, and no card of another conversation",
    "a card of no known conversation shows in none; each conversation it may belong to says where it is",
    "a form with neither key shows in no conversation; forms of other kinds stay as they are",
)


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    from _opencode_tree import PIN, make_tree, remove_tree, source_dir

    dst = tmp_path_factory.mktemp("opencode-card-owner") / "src"
    make_tree(dst, PIN, sorted(PATCHES.glob("*.patch"), key=lambda one: one.name))
    src = source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{name}/node_modules" for name in os.listdir(src / "packages")]]:
        link, target = dst / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    yield dst
    remove_tree(dst)


def _bun_cases(tree: Path, package: str, suite: str, report: Path) -> list[str]:
    from _opencode_tree import bun_environment, passed_test_names

    bun = _resolve_bun()
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "test", suite, "--reporter=junit", f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / package, env=env, capture_output=True, text=True, timeout=300)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    return sorted(passed_test_names(report))


def test_bun_the_chat_server_writes_the_conversation_of_the_open_call_on_each_form(patched_tree, tmp_path):
    """One open call: its conversation. A second conversation's form while the first waits on its card: the second.
    Free calls of two conversations: no owner, both named. A call with no conversation: no owner."""
    got = _bun_cases(patched_tree, "core", "test/erpclaw-form-owner.test.ts", tmp_path / "core.xml")
    assert got == sorted(CORE_CASES)


def test_bun_the_page_shows_a_conversation_its_own_card_and_the_line_for_a_card_of_no_known_conversation(
        patched_tree, tmp_path):
    """The chat page's choice of the card and of the line: a conversation's own card, the older one first; a card of
    no known conversation in none, and the line in each conversation it may belong to."""
    got = _bun_cases(patched_tree, "app", "src/session/requests/erpclaw-card-owner.test.ts", tmp_path / "page.xml")
    assert got == sorted(PAGE_CASES)


def test_bun_the_full_screen_chat_keeps_its_own_cards_and_the_line_for_a_card_of_no_known_conversation(
        patched_tree, tmp_path):
    """The full-screen chat's choice of the cards and of the line, the same as the page's; and its conversation screen
    draws the line from that choice, in the theme's text color."""
    got = _bun_cases(patched_tree, "tui", "test/erpclaw-card-owner.test.ts", tmp_path / "terminal.xml")
    assert got == sorted(TERMINAL_CASES)
    screen = (patched_tree / "packages/tui/src/routes/session/index.tsx").read_text(encoding="utf-8")
    shown = screen.index("<Show when={cardElsewhere()}>")
    assert screen.index("ErpclawCardOwner.CARD_ELSEWHERE_LINE", shown) - shown < 300
    assert "ErpclawCardOwner.ownForms(shared()" in screen
