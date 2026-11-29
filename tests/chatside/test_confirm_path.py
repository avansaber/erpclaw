"""The confirm path.

1. The card only (patch 17). For a books card that the chat draws, the
   dock shows neither the form's title ("books is requesting input", the
   core's text) nor its Dismiss and Submit bar; the card's own Yes, No
   and Change something are its only controls. Escape still cancels the
   form, which declines the card. Every other form keeps both.

2. Loading feedback (patch 19). A held send shows opencode's own busy
   state on the send button (the pin's ``Loader`` with ``aria-busy``,
   reused as it is). A click on New session before the page has its first
   answers (``/api/info``, the folder in ``/api/project``) used to do
   nothing; now the button shows the same busy state and the session
   opens once the page is ready, from that one click.

3. Plain error texts (patch 19). Each model provider error kind (the
   error's type, its status as the reference) shows one fixed plain
   sentence; the provider's own text never shows and goes to the chat
   server's log.

Static checks and the two ``bun`` suites run on a copy of the pinned
source with every patch applied in name order. Live checks need
``ERPCLAW_CHAT_PATH`` (the built program): a books card answered with
Yes, No, Change something and Escape; New session and a held send with
the page's answers held back; and a stand-in model service that answers
a quota error, another error and a rate limit.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402
from test_books_display import (  # noqa: E402
    INVOICE_FIELDS,
    LIVE_TODAY,
    _books_cookies,
    _browser_dir,
    _chromium_exe,
    _mint_code,
    _resolve_bun,
    _resolve_chat_binary,
    _session_url,
    _start_world,
    _stop_world,
    _tool_parts,
)

PATCHES = REPO / "chatside" / "patches"
PATCH_17 = PATCHES / "17-erpclaw-books-display.patch"
PATCH_19 = PATCHES / "19-erpclaw-confirm-path.patch"
PATCHES_README = PATCHES / "README.md"

DOCK = "packages/app/src/session/requests/session-elicitation-dock.tsx"
TITLEBAR = "packages/app/src/shell/titlebar/titlebar.tsx"
NEW_TAB_MENU = "packages/app/src/shell/titlebar/recently-closed-tabs-menu.tsx"
NEW_SESSION_WAIT = "packages/app/src/shell/titlebar/erpclaw-new-session-wait.ts"
EDITOR = "packages/app/src/composer/editor/editor.tsx"
MACHINE = "packages/app/src/composer/machine.ts"
APP_TEST = "packages/app/src/session/requests/erpclaw-confirm-path.test.ts"
PLAIN = "packages/session-ui/src/timeline/erpclaw-plain-errors.ts"
PLAIN_TEST = "packages/session-ui/src/timeline/erpclaw-plain-errors.test.ts"
PROJECTION = "packages/session-ui/src/timeline/projection.ts"
NEXT_PROJECTION = "packages/session-ui/src/timeline-next/projection.ts"
NEXT_ERRORS = "packages/session-ui/src/timeline-next/errors.ts"
STEP = "packages/core/src/session/runner/step.ts"
TO_SESSION_ERROR = "packages/core/src/session/to-session-error.ts"
CORE_MCP = "packages/core/src/mcp/index.ts"

PATCH_19_FILES = {NEW_SESSION_WAIT, TITLEBAR, NEW_TAB_MENU, APP_TEST, PLAIN, PLAIN_TEST,
                  PROJECTION, NEXT_PROJECTION, NEXT_ERRORS, STEP}

EXPECTED_APP_BUN_PASS = 5
EXPECTED_PLAIN_BUN_PASS = 5

# The plain sentences (patch 19's erpclaw-plain-errors.ts holds the same).
RATE_LIMIT_TEXT = ("The AI service is busy right now. Your books are safe. "
                   "Please wait a minute, then try again.")
QUOTA_TEXT = ("The AI service is not available now. Your books are safe. "
              "Please try again later, or tell your administrator.")
OTHER_TEXT = ("The AI service could not answer. Your books are safe. "
              "Please try again, or tell your administrator.")
RETRY_TEXT = "The AI service did not answer. Your books are safe. Trying again."

HIDE_HEADER = "[&_[data-slot=question-header]]:!hidden"
HIDE_FOOTER = "[&_[data-slot=question-footer]]:!hidden"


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


def _added_text(patch: Path, name: str) -> str:
    out: list[str] = []
    inside = False
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
            continue
        if inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _code(text: str) -> str:
    """The text without its comment lines."""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith(("//", "*", "/*", "{/*")))


def _copy_pin(tmp_path_factory, name: str) -> Path:
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp(name) / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    return dst


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    return _copy_pin(tmp_path_factory, "opencode-confirm-clean")


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = _copy_pin(tmp_path_factory, "opencode-confirm-patched")
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH_17 in patches and PATCH_19 in patches
    assert patches.index(PATCH_19) > patches.index(PATCH_17)
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def _link_modules(tree: Path) -> None:
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


# ---------------------------------------------------------------------------
# The patches
# ---------------------------------------------------------------------------

def test_patch_19_exists_and_reaches_only_its_files():
    assert PATCH_19.is_file(), f"missing patch file: {PATCH_19}"
    _run(["git", "apply", "--stat", str(PATCH_19)], cwd=REPO)
    files = set(_patch_files(PATCH_19))
    assert files == PATCH_19_FILES, sorted(files ^ PATCH_19_FILES)
    # Patch 15's files (new-session/view.tsx, home/route.tsx) and the dock
    # (patch 17) are not changed here.
    for name in ("packages/app/src/new-session/view.tsx", "packages/app/src/home/route.tsx", DOCK):
        assert name not in files, name


def test_patch_17_changes_the_dock_for_item_1():
    added = _added_text(PATCH_17, DOCK)
    assert "ERPClaw confirm path" in added
    assert HIDE_HEADER in added and HIDE_FOOTER in added
    assert DOCK not in _patch_files(PATCH_19)


def test_patches_readme_names_both_changes():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH_19.name in text
    line17 = next(line for line in text.splitlines() if line.startswith(f"- {PATCH_17.name}:"))
    assert "card only" in line17, line17
    line19 = next(line for line in text.splitlines() if line.startswith(f"- {PATCH_19.name}:"))
    for part in ("New session", "busy", "plain", "log"):
        assert part in line19, (part, line19)


def test_patch_19_applies_after_the_other_patches(patched_tree):
    assert (patched_tree / PLAIN).is_file()
    assert (patched_tree / NEW_SESSION_WAIT).is_file()


# ---------------------------------------------------------------------------
# The card only
# ---------------------------------------------------------------------------

def test_pin_dock_draws_the_title_and_the_bar_for_every_form(clean_tree):
    mcp = (clean_tree / CORE_MCP).read_text(encoding="utf-8")
    assert mcp.count("title: `${input.server} is requesting input`") == 2
    dock = (clean_tree / DOCK).read_text(encoding="utf-8")
    assert "<bdi>{props.request.title}</bdi>" in dock
    assert "onClick={dock.dismiss}" in dock
    assert "isBooksCard" not in dock


def test_patched_dock_draws_the_card_only_for_a_books_card(patched_tree):
    dock = (patched_tree / DOCK).read_text(encoding="utf-8")
    # The title and the bar are not drawn for a books card ...
    header = dock[dock.index("header={"):dock.index("footer={")]
    assert header.index("<Show when={!isBooksCard()}>") < header.index("<bdi>{props.request.title}</bdi>")
    footer = dock[dock.index("footer={") + len("footer={"):dock.index('<div data-slot="elicitation-fields">')]
    assert footer.lstrip().startswith("<Show when={!isBooksCard()}>"), footer[:120]
    assert "onClick={dock.dismiss}" in footer and "onClick={submit}" in footer
    # ... and the prompt's header and footer slots stay hidden.
    assert f'"{HIDE_HEADER}": isBooksCard(),' in dock
    assert f'"{HIDE_FOOTER}": isBooksCard(),' in dock
    # The core keeps its title; only the dock hides it.
    mcp = (patched_tree / CORE_MCP).read_text(encoding="utf-8")
    assert mcp.count("title: `${input.server} is requesting input`") == 2
    # Escape still cancels every form, unguarded.
    escape = dock[dock.index('event.key === "Escape"'):dock.index('event.key === "Enter"')]
    assert "dock.dismiss()" in escape
    assert "isBooksCard" not in escape


# ---------------------------------------------------------------------------
# Loading feedback
# ---------------------------------------------------------------------------

def test_pin_shows_a_held_send_busy_and_loses_an_early_new_session_click(clean_tree):
    # What the pin already shows while a send is held: reused as it is.
    machine = (clean_tree / MACHINE).read_text(encoding="utf-8")
    assert 'busy: state.type === "held" || state.type === "preparing" || state.type === "handing-off",' in machine
    editor = (clean_tree / EDITOR).read_text(encoding="utf-8")
    assert '<Loader class="size-4" />' in editor
    assert "aria-busy={props.busy && !props.stopping}" in editor
    # The pin's New session: a click with nowhere to open does nothing.
    titlebar = (clean_tree / TITLEBAR).read_text(encoding="utf-8")
    assert "const openNewTab = () => openDraft(uuid())" in titlebar
    assert "Returns false when there is nothing to open it in." in titlebar
    menu = (clean_tree / NEW_TAB_MENU).read_text(encoding="utf-8")
    assert "Loader" not in menu and "aria-busy" not in menu


def test_patched_new_session_keeps_the_click_and_shows_the_busy_state(patched_tree):
    titlebar = (patched_tree / TITLEBAR).read_text(encoding="utf-8")
    assert "const newSessionWait = createNewSessionWait({ open: openDraft, id: uuid })" in titlebar
    assert "const openNewTab = () => newSessionWait.open()" in titlebar
    assert "const openNewTab = () => openDraft(uuid())" not in titlebar
    assert titlebar.count("busy={newSessionWait.busy()}") == 2
    menu = (patched_tree / NEW_TAB_MENU).read_text(encoding="utf-8")
    assert 'import { Loader } from "@opencode/ui/loader"' in menu
    assert 'icon={props.busy ? <Loader class="size-4" /> : <Icon name="plus" />}' in menu
    assert menu.count("aria-busy={props.busy ?? false}") == 2
    wait = (patched_tree / NEW_SESSION_WAIT).read_text(encoding="utf-8")
    assert "if (timer !== undefined) return true" in wait, "a second click opens nothing more"
    assert "if (input.open(draftID)) stop()" in wait
    # The held send is opencode's own state, unchanged by the patches.
    machine = (patched_tree / MACHINE).read_text(encoding="utf-8")
    assert 'busy: state.type === "held" || state.type === "preparing" || state.type === "handing-off",' in machine
    editor = (patched_tree / EDITOR).read_text(encoding="utf-8")
    assert "aria-busy={props.busy && !props.stopping}" in editor


# ---------------------------------------------------------------------------
# Plain error texts
# ---------------------------------------------------------------------------

def test_pin_shows_the_providers_own_text(clean_tree):
    to_error = (clean_tree / TO_SESSION_ERROR).read_text(encoding="utf-8")
    assert "?? reason.message," in to_error
    projection = (clean_tree / PROJECTION).read_text(encoding="utf-8")
    assert 'text: unwrapErrorMessage(message.error?.message ?? ""),' in projection
    assert "erpclaw-plain-errors" not in projection
    step = (clean_tree / STEP).read_text(encoding="utf-8")
    assert "model provider error" not in step


def test_patched_errors_show_one_plain_sentence_by_kind(patched_tree):
    plain = (patched_tree / PLAIN).read_text(encoding="utf-8")
    for text in (RATE_LIMIT_TEXT, QUOTA_TEXT, OTHER_TEXT, RETRY_TEXT):
        assert f'"{text}"' in plain, text
    code = _code(plain)
    # Rule 6: chosen by the error's type and status only, never by its words.
    assert ".message" not in code
    assert "RegExp" not in code and ".test(" not in code and ".match(" not in code
    assert ".includes(" not in code
    for text in (RATE_LIMIT_TEXT, QUOTA_TEXT, OTHER_TEXT, RETRY_TEXT):
        assert "limit" not in text.lower() and "account" not in text.lower()
    # Both timelines and both retry rows use it; the core keeps the
    # provider's text for the API and logs it.
    for name in (PROJECTION, NEXT_ERRORS):
        text = (patched_tree / name).read_text(encoding="utf-8")
        assert "const plain = plainProviderError(message.error)" in text, name
        assert "if (plain !== undefined) return { text: plain }" in text, name
    for name in (PROJECTION, NEXT_PROJECTION):
        text = (patched_tree / name).read_text(encoding="utf-8")
        assert "message: plainProviderRetry(message.retry.error) ?? message.retry.error.message," in text, name
    step = (patched_tree / STEP).read_text(encoding="utf-8")
    assert 'yield* Effect.logWarning("model provider error", {' in step
    assert "text: ErpclawStepLimit.withoutKeys(llmError.message)," in step
    to_error = (patched_tree / TO_SESSION_ERROR).read_text(encoding="utf-8")
    assert "?? reason.message," in to_error


# ---------------------------------------------------------------------------
# The bun suites
# ---------------------------------------------------------------------------

def test_bun_app_confirm_path(patched_tree):
    """The dock draws a books card only (title and bar gone, Escape cancels),
    another form keeps both; New session waits busy and opens once; a held
    send is busy."""
    bun = _resolve_bun()
    _link_modules(patched_tree)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=browser", "--isolate",
         "--preload", "./happydom.ts",
         "--preload", "./src/session/requests/books-inbox-tsx-preload.ts",
         f"./{Path(APP_TEST).relative_to('packages/app').as_posix()}"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_APP_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


def test_bun_plain_errors(patched_tree):
    """Each provider kind's sentence, in both timelines and the retry row."""
    bun = _resolve_bun()
    _link_modules(patched_tree)
    package = patched_tree / "packages" / "session-ui"
    r = subprocess.run([bun, "test", Path(PLAIN_TEST).relative_to("packages/session-ui").as_posix()],
                       cwd=package, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_PLAIN_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


# ---------------------------------------------------------------------------
# Live: a books card shows the card only
# ---------------------------------------------------------------------------

CARD_SCRIPT = r"""
// Live check: the dock draws a books card only, and Yes, No, Change
// something and Escape work as before. Reads env (CONFIRM_URL, CONFIRM_EXE,
// CONFIRM_MODE, CONFIRM_COOKIES) and prints one line "CONFIRM-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.CONFIRM_URL ?? ""
const exe = process.env.CONFIRM_EXE ?? ""
const mode = process.env.CONFIRM_MODE ?? ""
const cookies = JSON.parse(process.env.CONFIRM_COOKIES ?? "[]")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const context = await browser.newContext({ serviceWorkers: "block" })
    if (cookies.length > 0) await context.addCookies(cookies)
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const dock = page.locator('[data-component="session-elicitation-dock"]').first()
    await dock.waitFor({ timeout: 90000 })
    const card = dock.locator('[data-component="erpclaw-books-card"]').first()
    await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 60000 })
    const result: Record<string, unknown> = { ok: true, mode, pageerrors }
    result.chrome = await page.evaluate(() => {
      const root = document.querySelector('[data-component="session-elicitation-dock"]') as HTMLElement
      const slot = (name: string) => {
        const el = root.querySelector(`[data-slot="${name}"]`) as HTMLElement | null
        return el ? getComputedStyle(el).display : "absent"
      }
      const visible = (el: Element) => (el as HTMLElement).offsetParent !== null
      return {
        dockText: (root.innerText ?? "").slice(0, 6000),
        pageText: (document.body.innerText ?? "").slice(0, 30000),
        buttons: Array.from(root.querySelectorAll("button")).map((b) => ((b as HTMLElement).innerText ?? "").trim()),
        visibleButtons: Array.from(root.querySelectorAll("button")).filter(visible).map((b) => ((b as HTMLElement).innerText ?? "").trim()),
        header: slot("question-header"),
        footer: slot("question-footer"),
        titles: root.querySelectorAll('[data-slot="question-header-title"]').length,
        yes: root.querySelectorAll('[data-slot="books-card-yes"]').length,
        no: root.querySelectorAll('[data-slot="books-card-no"]').length,
        change: root.querySelectorAll('[data-slot="books-card-change-open"]').length,
      }
    })
    const state = card.locator('[data-slot="books-card-state"]')
    if (mode === "yes") {
      await card.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      await state.filter({ hasText: "You said yes" }).waitFor({ timeout: 30000 })
      result.stateText = await state.first().innerText().catch(() => "")
    } else if (mode === "no") {
      await card.locator('[data-slot="books-card-no"]').click({ timeout: 10000 })
      await state.filter({ hasText: "You said no" }).waitFor({ timeout: 30000 })
      result.stateText = await state.first().innerText().catch(() => "")
    } else if (mode === "change") {
      await card.locator('[data-slot="books-card-change-open"]').click({ timeout: 10000 })
      await card.locator('[data-slot="books-card-note"]').fill("Make it 3 please.", { timeout: 10000 })
      await card.locator('[data-slot="books-card-change-send"]').click({ timeout: 10000 })
      await state.filter({ hasText: "asked for a change" }).waitFor({ timeout: 30000 })
      result.stateText = await state.first().innerText().catch(() => "")
    } else if (mode === "escape") {
      // Focus inside the dock, as a person who tabs to the card, then Escape.
      await card.locator('[data-slot="books-card-no"]').focus({ timeout: 10000 })
      await page.keyboard.press("Escape")
      await dock.waitFor({ state: "detached", timeout: 30000 })
      result.closed = true
    } else {
      throw new Error(`unknown mode: ${mode}`)
    }
    console.log("CONFIRM-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("CONFIRM-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_script(work: Path, script: str, env_extra: dict, timeout: int = 400) -> dict:
    bun = _resolve_bun()
    path = work / "live.ts"
    path.write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env["CONFIRM_EXE"] = _chromium_exe()
    env.update(env_extra)
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=timeout, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("CONFIRM-RESULT "):] for line in out.splitlines()
             if line.startswith("CONFIRM-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_books_card_shows_the_card_only(tmp_path, monkeypatch):
    """No title and no Dismiss or Submit bar; Yes, No, Change something and
    Escape answer the card as before."""
    from tests.support import chatcheck

    modes = ["yes", "no", "change", "escape"]
    script = []
    for _ in modes:
        script += [{"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
                   {"text": "Done."}]
    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "card", script, monkeypatch, open_page=False)
    try:
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        work = _browser_dir(tmp_path)
        seen_forms: set = set()
        results = {}
        for mode in modes:
            chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
            form = chatcheck.wait_for_form(chat, seen_forms, 120)
            assert form, f"no approval form appeared for the {mode} card"
            seen_forms.add(form["id"])
            results[mode] = _run_script(work, CARD_SCRIPT, {
                "CONFIRM_URL": _session_url(chat, sid), "CONFIRM_MODE": mode,
                "CONFIRM_COOKIES": json.dumps(cookies)})
            assert chat.wait_idle(sid, 120), f"the {mode} turn did not end"
        for mode, seen in results.items():
            assert seen["pageerrors"] == [], (mode, seen["pageerrors"])
            chrome = seen["chrome"]
            assert "is requesting input" not in chrome["dockText"], (mode, chrome["dockText"])
            assert "is requesting input" not in chrome["pageText"], mode
            assert chrome["titles"] == 0, (mode, chrome)
            assert "Dismiss" not in chrome["buttons"] and "Submit" not in chrome["buttons"], (mode, chrome["buttons"])
            assert chrome["header"] == "none" and chrome["footer"] == "none", (mode, chrome)
            assert (chrome["yes"], chrome["no"], chrome["change"]) == (1, 1, 1), (mode, chrome)
            assert len(chrome["visibleButtons"]) >= 3, (mode, chrome)
        assert "You said yes" in results["yes"]["stateText"]
        assert "You said no" in results["no"]["stateText"]
        assert "asked for a change" in results["change"]["stateText"]
        assert results["escape"].get("closed") is True
        # The four answers in the order of the turns: Yes posts, No and
        # Escape decline, Change something asks for a change.
        raw = sorted((message for message in chat.raw_messages(sid) if isinstance(message, dict)),
                     key=lambda message: (message.get("time") or {}).get("created") or 0)
        kinds = [json.loads(part["text"]).get("kind") for part in _tool_parts(raw)
                 if part["name"] == "books_create_invoice"]
        assert kinds == ["posted", "declined", "change_asked", "declined"], kinds
    finally:
        _stop_world(books, chat, mock_server, server_proc)


# ---------------------------------------------------------------------------
# Live: New session and a held send show the busy state
# ---------------------------------------------------------------------------

BUSY_SCRIPT = r"""
// Live check: with the page's first answers held back, a click on
// New session shows the busy state and opens the session once the answers
// come (one click, one session); with the agent list held back, a send is
// held and its button shows the busy state until it goes. Reads env
// (CONFIRM_HOME, CONFIRM_EXE) and prints one line "CONFIRM-RESULT {...}".
import { chromium } from "@playwright/test"

const home = process.env.CONFIRM_HOME ?? ""
const exe = process.env.CONFIRM_EXE ?? ""
const origin = new URL(home).origin
const newSession = 'button[aria-label="New session"]'

function gate() {
  let open: () => void = () => {}
  const opened = new Promise<void>((resolve) => (open = resolve))
  return { open, opened }
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  const result: Record<string, unknown> = { ok: false }
  try {
    // 1. New session before /api/info and /api/project answer.
    {
      const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
      const held = gate()
      const holding: string[] = []
      await context.route(
        (url: URL) => url.origin === origin && (url.pathname === "/api/info" || url.pathname === "/api/project"),
        async (route: any) => {
          holding.push(new URL(route.request().url()).pathname)
          await held.opened
          await route.continue()
        },
      )
      const page = await context.newPage()
      const pageerrors: string[] = []
      page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 500)))
      const drafts = new Set<string>()
      page.on("framenavigated", (frame: any) => {
        const id = new URL(frame.url()).searchParams.get("draftId")
        if (frame === page.mainFrame() && id) drafts.add(id)
      })
      await page.goto(home, { waitUntil: "domcontentloaded", timeout: 60000 })
      const button = page.locator(newSession).first()
      await button.waitFor({ timeout: 60000 })
      for (let i = 0; i < 200 && !holding.includes("/api/project"); i++) await page.waitForTimeout(50)
      result.heldBeforeClick = [...holding]
      await button.click({ timeout: 10000 })
      await page.locator(`${newSession}[aria-busy="true"]`).first().waitFor({ timeout: 10000 })
      result.loaderWhileWaiting = await button.locator('[data-component="loader-v2"]').count()
      result.pathWhileWaiting = new URL(page.url()).pathname
      // A second, impatient click while the first waits.
      await button.click({ timeout: 10000 })
      await page.waitForTimeout(1000)
      result.pathAfterSecondClick = new URL(page.url()).pathname
      result.busyAfterSecondClick = await button.getAttribute("aria-busy")
      held.open()
      await page.waitForURL(/\/new-session/, { timeout: 60000 })
      await page.locator('[contenteditable="true"]').first().waitFor({ timeout: 60000 })
      await page.waitForTimeout(1000)
      result.busyAfterOpen = await page.locator(newSession).first().getAttribute("aria-busy")
      result.loaderAfterOpen = await page.locator(newSession).first().locator('[data-component="loader-v2"]').count()
      result.drafts = [...drafts]
      result.newSessionErrors = pageerrors
      await context.close()
    }
    // 2. A send while the agent list is still out is held, busy, then sent.
    {
      const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
      const held = gate()
      await context.route(
        (url: URL) => url.origin === origin && url.pathname === "/api/agent",
        async (route: any) => {
          await held.opened
          await route.continue()
        },
      )
      const page = await context.newPage()
      const pageerrors: string[] = []
      page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 500)))
      const posts: string[] = []
      page.on("response", (res: any) => {
        const url = new URL(res.url())
        if (url.origin === origin && res.request().method() === "POST" && url.pathname.startsWith("/api/session"))
          posts.push(`${res.status()} ${url.pathname.replace(/ses_[A-Za-z0-9]+/g, ":id")}`)
      })
      const project = page.waitForResponse((res: any) => new URL(res.url()).pathname === "/api/project", { timeout: 60000 })
      await page.goto(home, { waitUntil: "domcontentloaded", timeout: 60000 })
      await project
      await page.locator(newSession).first().click({ timeout: 60000 })
      await page.waitForURL(/\/new-session/, { timeout: 60000 })
      const composer = page.locator('[contenteditable="true"]').first()
      await composer.waitFor({ timeout: 60000 })
      await composer.click()
      await page.keyboard.type("How much do our customers owe us?")
      await page.keyboard.press("Enter")
      const send = page.locator('[data-action="composer-submit"]').first()
      await page.locator('[data-action="composer-submit"][aria-busy="true"]').first().waitFor({ timeout: 10000 })
      result.sendLoader = await send.locator('[data-component="loader-v2"]').count()
      await page.waitForTimeout(1000)
      result.postsWhileHeld = [...posts]
      held.open()
      await page.waitForResponse(
        (res: any) => res.request().method() === "POST" && /\/api\/session\/ses_[A-Za-z0-9]+\/prompt$/.test(new URL(res.url()).pathname),
        { timeout: 60000 },
      )
      result.postsAfter = [...posts]
      result.sendErrors = pageerrors
      await context.close()
    }
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 3000)
  } finally {
    console.log("CONFIRM-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main()
"""


def _home_url(chat) -> str:
    token = base64.b64encode(f"opencode:{chat._password}".encode()).decode()
    return f"{chat._base_url}/?auth_token={urllib.parse.quote(token)}"


def _plain_chat(tmp_path: Path, mock_url: str):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    cfg = S.render(books_url=__import__("tests.books_standin", fromlist=["url"]).url(), model="mock/mock-small", mock_url=mock_url)
    chat = chatdrive.Chat(
        chat_path=chat_path,
        books_url=__import__("tests.books_standin", fromlist=["url"]).url(),
        books_token="-".join(["dummy", "entry", "for", "confirm"]),
        books_today=LIVE_TODAY,
        trial_dir=str(tmp_path / "trial"),
        settings=cfg,
        keep_keys=(),
    )
    chat.start()
    return chat


def test_live_new_session_and_a_held_send_show_the_busy_state(tmp_path):
    """New session clicked before the page's first answers: busy, then one
    session opens. A held send: its button is busy until the send goes."""
    _resolve_chat_binary()
    mock_server, mock_url = mock_model_mod.start([{"text": "Your customers owe nothing."}])
    chat = None
    try:
        chat = _plain_chat(tmp_path, mock_url)
        # As on a running box, the server already knows its folder. (On a
        # fresh server's very first page the folder's project arrives by the
        # event stream, which is not held, and the click opens at once.)
        chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        seen = _run_script(_browser_dir(tmp_path), BUSY_SCRIPT, {"CONFIRM_HOME": _home_url(chat)})
        assert "/api/project" in seen["heldBeforeClick"], seen
        assert seen["loaderWhileWaiting"] == 1, seen
        assert seen["pathWhileWaiting"] == "/", seen
        assert seen["pathAfterSecondClick"] == "/", seen
        assert seen["busyAfterSecondClick"] == "true", seen
        assert seen["busyAfterOpen"] == "false", seen
        assert seen["loaderAfterOpen"] == 0, seen
        assert len(seen["drafts"]) == 1, seen
        assert seen["newSessionErrors"] == [], seen
        assert seen["sendLoader"] == 1, seen
        assert seen["postsWhileHeld"] == [], seen
        assert "200 /api/session" in seen["postsAfter"], seen
        assert "200 /api/session/:id/prompt" in seen["postsAfter"], seen
        assert seen["sendErrors"] == [], seen
    finally:
        if chat is not None:
            chat.stop()
        mock_server.shutdown()
        mock_server.server_close()


# ---------------------------------------------------------------------------
# Live: provider errors show plain sentences; the raw text is in the log
# ---------------------------------------------------------------------------

RAW = {
    "quota": "This request requires more credits on your account. confirm-raw-quota",
    "other": "You have reached your specified API usage limits. confirm-raw-other",
    "rate": "Rate limit reached for requests on your organization. confirm-raw-rate",
}
STATUS = {"quota": 402, "other": 400, "rate": 429}
KIND = {"quota": "insufficient_quota", "other": "invalid_request_error", "rate": "rate_limit_error"}


class _ErrorModel(ThreadingHTTPServer):
    """A stand-in model service that answers each call with the error of its mode."""

    daemon_threads = True

    def __init__(self):
        self.mode = "quota"
        self.calls: dict[str, int] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length:
                    self.rfile.read(length)
                mode = outer.mode
                outer.calls[mode] = outer.calls.get(mode, 0) + 1
                body = json.dumps({"error": {"message": RAW[mode], "type": KIND[mode]}}).encode()
                self.send_response(STATUS[mode])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}/"
        threading.Thread(target=self.serve_forever, daemon=True).start()


ERROR_SCRIPT = r"""
// Live check: each provider error shows its plain sentence, never the
// provider's text. CONFIRM_SESSIONS is a JSON list of {"name", "url", "retry"};
// a retry session is opened first and shows the retry banner before its
// error. Prints one line "CONFIRM-RESULT {...}".
import { chromium } from "@playwright/test"

const exe = process.env.CONFIRM_EXE ?? ""
const sessions = JSON.parse(process.env.CONFIRM_SESSIONS ?? "[]")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  const result: Record<string, unknown> = { ok: false }
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 500)))
    const seen: Record<string, unknown> = {}
    for (const one of sessions) {
      await page.goto(one.url, { waitUntil: "domcontentloaded", timeout: 60000 })
      const entry: Record<string, unknown> = {}
      if (one.retry) {
        const banner = page.locator('[data-kind="session-retry-card"]').first()
        await banner.waitFor({ timeout: 90000 })
        entry.retryText = await banner.innerText()
        entry.retryHtml = await page.evaluate(() => document.documentElement.outerHTML)
      }
      const card = page.locator('[data-kind="session-error-card"]').first()
      await card.waitFor({ timeout: one.retry ? 240000 : 90000 })
      entry.errorText = await card.innerText()
      entry.bodyText = await page.evaluate(() => document.body.innerText)
      entry.html = await page.evaluate(() => document.documentElement.outerHTML)
      seen[one.name] = entry
    }
    result.seen = seen
    result.pageerrors = pageerrors
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 3000)
  } finally {
    console.log("CONFIRM-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main()
"""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def test_live_provider_errors_show_plain_sentences(tmp_path):
    """A quota error, another error (a real one) and a rate
    limit each show their plain sentence; the provider's text is only in
    the chat server's log."""
    _resolve_chat_binary()
    model = _ErrorModel()
    chat = None
    try:
        chat = _plain_chat(tmp_path, model.url)
        mock = {"providerID": "mock", "id": "mock-small"}
        sids = {}
        for name in ("quota", "other"):
            model.mode = name
            sids[name] = chat.session(name, mock)
            chat.prompt(sids[name], "List my invoices.")
            assert chat.wait_idle(sids[name], 120), f"the {name} turn did not end"
        model.mode = "rate"
        sids["rate"] = chat.session("rate", mock)
        chat.prompt(sids["rate"], "List my invoices.")
        sessions = [{"name": "rate", "url": _session_url(chat, sids["rate"]), "retry": True},
                    {"name": "quota", "url": _session_url(chat, sids["quota"]), "retry": False},
                    {"name": "other", "url": _session_url(chat, sids["other"]), "retry": False}]
        seen = _run_script(_browser_dir(tmp_path), ERROR_SCRIPT,
                           {"CONFIRM_SESSIONS": json.dumps(sessions)}, timeout=500)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        want = {
            "quota": f"{QUOTA_TEXT} (Provider request failed with HTTP 402)",
            "other": f"{OTHER_TEXT} (Provider request failed with HTTP 400)",
            "rate": f"{RATE_LIMIT_TEXT} (Provider request failed with HTTP 429)",
        }
        for name, entry in seen["seen"].items():
            assert _norm(entry["errorText"]) == want[name], (name, entry["errorText"])
            for raw in RAW.values():
                marker = raw.rsplit(" ", 1)[-1]
                assert marker not in entry["bodyText"], (name, marker)
                assert marker not in entry["html"], (name, marker)
            for words in ("usage limits", "credits", "your account", "your organization"):
                assert words not in entry["bodyText"], (name, words)
        rate = seen["seen"]["rate"]
        assert RETRY_TEXT in _norm(rate["retryText"]), rate["retryText"]
        assert RAW["rate"].rsplit(" ", 1)[-1] not in rate["retryHtml"]
        # Each kind reached the model service; the quota error and the other
        # error were not tried again, the rate limit was.
        assert model.calls.get("quota") == 1 and model.calls.get("other") == 1, model.calls
        assert model.calls.get("rate", 0) > 1, model.calls
        # The provider's own text is in the chat server's log.
        logs = sorted((tmp_path / "trial" / "data").rglob("*.log"))
        assert logs, "the chat server wrote no log file"
        text = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in logs)
        for name, raw in RAW.items():
            lines = [line for line in text.splitlines()
                     if "model provider error" in line and raw.rsplit(" ", 1)[-1] in line]
            assert lines, f"no log line holds the {name} provider text"
            assert f"status={STATUS[name]}" in lines[0], lines[0]
    finally:
        if chat is not None:
            chat.stop()
        model.shutdown()
        model.server_close()
