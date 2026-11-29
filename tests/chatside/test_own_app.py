"""ERPClaw looks and works as its own app in the web app.

One new patch on top, ``20-erpclaw-own-app.patch``:

1. A new session shows ERPClaw's name in place of opencode's animated logo
   (``new-session/wordmark.tsx``, with its pin board and brick game), and on
   this browser's first run one line on what ERPClaw does and fixed example
   questions; a click on one fills the input through the refusal choice's
   window event (``erpclaw:books-choice``) and sends nothing. The first run
   ends when this browser sends its first message.
2. The input box reads "Ask about your books, or tell me what to record": no
   commands, no context, no "Ask anything".
3. The header shows ERPClaw with the books' company, the value of the Company
   row that the books server puts first on every card; a new session shows
   the company too.
4. The header's chip: "Signed in to books as <name>" with Sign out, from
   ``GET /books/api/me`` and the sign-in card of patch 14, in place of the
   corner box; after a sign-out the signed-out line of patch 16.
5. One help card after the first successful sign-in in this browser (stored
   app state, never the person's words); it can be closed and does not come
   back.
7. The model picker and the token and cost counter stay.

The read card's Details fold and a ``loaded`` result that folds into
Details change the read card's files, ``erpclaw-books-results.ts`` and
``erpclaw-books-results-view.tsx``, which
``test_list_rows.py::test_only_patch_11_and_patch_18_touch_the_read_card``
keeps to patches 11 and 18 only. They wait for that pin to change.

Static checks and the bun suites run on a copy of the pinned source with every
patch applied in name order. The live checks need ``ERPCLAW_CHAT_PATH`` (the
built program), the stand-in model and made-up books.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_chatside_route_header import _resolve_source_dir  # noqa: E402
from test_books_card import (  # noqa: E402
    INVOICE_FIELDS,
    _browser_dir,
    _chromium_exe,
    _mint_code,
    _resolve_bun,
    _resolve_chat_binary,
    _session_url,
    _start_world,
    _stop_world,
    _wait_for_form,
)
from test_books_display import (  # noqa: E402
    MADE_UP,
    _request,
    _same_origin_scripts,
    _start_serve,
    _stop,
)

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "20-erpclaw-own-app.patch"
PATCHES_README = PATCHES / "README.md"

APP = "packages/app/src"
VIEW = f"{APP}/new-session/view.tsx"
SCREEN = f"{APP}/new-session/screen.tsx"
WELCOME = f"{APP}/new-session/erpclaw-welcome.tsx"
OWN_APP = f"{APP}/session/requests/erpclaw-own-app.ts"
OWN_APP_TEST = f"{APP}/session/requests/erpclaw-own-app.test.ts"
SIGN_IN = f"{APP}/session/requests/books-sign-in.ts"
CARD = f"{APP}/session/requests/books-card.ts"
CHIP = f"{APP}/shell/titlebar/erpclaw-books-chip.tsx"
TITLEBAR = f"{APP}/shell/titlebar/titlebar.tsx"
COMPOSER_MODEL = f"{APP}/composer/model.ts"
APP_EN = f"{APP}/runtime/i18n/en.ts"
UI_EN = "packages/ui/src/i18n/en.ts"
TOOLS = "packages/session-ui/src/tools"
RESULTS_TS = f"{TOOLS}/erpclaw-books-results.ts"
RESULTS_VIEW = f"{TOOLS}/erpclaw-books-results-view.tsx"

PATCH_FILES = {
    COMPOSER_MODEL, WELCOME, SCREEN, VIEW, APP_EN, CARD, SIGN_IN, OWN_APP_TEST,
    OWN_APP, CHIP, TITLEBAR, UI_EN,
}

EXPECTED_APP_BUN_PASS = 11

PLACEHOLDER = "Ask about your books, or tell me what to record"
SIGNED_OUT_LINE = "You signed out of the books. The chat stays open."
COMPANY = "Stark Manufacturing"
EXAMPLES = [
    "How much do our customers owe us?",
    "Which invoices are not paid yet?",
    "What did we record today?",
    "Record an expense of 45.00 for office supplies, paid today",
]
# The upstream texts these items replace: the input box's and the animated
# logo's own marks.
GONE_TEXTS = ("Ask anything", "new-session-wordmark", "wordmark-box", "wordmark-lodger")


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


def _added(patch: Path, name: str) -> str:
    """The added lines of one file of a patch."""
    lines, inside = [], False
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
            continue
        if inside and line.startswith("+") and not line.startswith("+++"):
            lines.append(line[1:])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_20_exists_and_reaches_only_its_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    files = _patch_files(PATCH)
    assert len(files) == len(set(files)), files
    assert set(files) == PATCH_FILES, sorted(set(files) ^ PATCH_FILES)
    # The tests are new files; no earlier suite changes (their counts are pinned).
    tests = sorted(name for name in files if name.endswith(".test.ts"))
    assert tests == [OWN_APP_TEST], tests
    # The read card's files stay with patches 11 and 18 (test_list_rows).
    assert RESULTS_TS not in files and RESULTS_VIEW not in files
    text = PATCH.read_text(encoding="utf-8")
    for name in (OWN_APP_TEST, OWN_APP, WELCOME, CHIP):
        assert f"--- /dev/null\n+++ b/{name}" in text, f"{name} is not a new file"


def test_patches_readme_names_patch_20_last():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    assert text.index(PATCH.name) > text.index("19-erpclaw-confirm-path.patch")
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PATCH.name) > names.index("19-erpclaw-confirm-path.patch"), names


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-own-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert patches.index(PATCH) > patches.index(PATCHES / "19-erpclaw-confirm-path.patch"), [p.name for p in patches]
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def _read(tree: Path, name: str) -> str:
    return (tree / name).read_text(encoding="utf-8")


def test_a_new_session_draws_the_welcome_and_no_animated_logo(patched_tree):
    view = _read(patched_tree, VIEW)
    assert "<ErpclawWelcome />" in view
    for gone in ("NewSessionWordmark", "NewSessionPinBoard", "NewSessionBrickBreaker",
                 'from "./wordmark"', 'from "./pin-board"', 'from "./brick-breaker"',
                 'from "./wordmark-machine"'):
        assert gone not in view, gone
    # Patch 17's checks of this file still hold.
    assert "export const ProviderTipSchema" in view
    assert "NewSessionTips" not in view
    # Nothing that the app loads draws the logo any more: only its own
    # modules and their stories name it.
    logo = re.compile(r'from "(?:\./|@/new-session/)(?:wordmark|pin-board|brick-breaker)(?:-machine)?"')
    holders = []
    for path in (patched_tree / APP).rglob("*.ts*"):
        rel = path.relative_to(patched_tree).as_posix()
        if ".stories." in rel or rel.endswith(".test.ts"):
            continue
        if rel.startswith(f"{APP}/new-session/") and Path(rel).stem.split(".")[0] in (
                "wordmark", "pin-board", "brick-breaker", "wordmark-machine",
                "pin-board-machine", "brick-breaker-machine", "pin-quads", "pin-sound"):
            continue
        if logo.search(path.read_text(encoding="utf-8")):
            holders.append(rel)
    assert holders == [], holders
    welcome = _read(patched_tree, WELCOME)
    assert 'from "@opencode/ui/button"' in welcome
    assert "dispatchErpclawChoice(window, text)" in welcome


def test_an_example_fills_the_draft_like_a_refusal_choice_and_sends_nothing(patched_tree):
    own = _read(patched_tree, OWN_APP)
    assert 'ERPCLAW_CHOICE_EVENT = "erpclaw:books-choice"' in own
    results = _read(patched_tree, RESULTS_TS)
    assert 'BOOKS_CHOICE_EVENT = "erpclaw:books-choice"' in results
    screen = _read(patched_tree, SCREEN)
    assert "makeEventListener(window, ERPCLAW_CHOICE_EVENT" in screen
    assert "composer.adapter.state.set([{ type: \"text\", content: text, start: 0, end: text.length }], text.length)" in screen
    listener = screen[screen.index("makeEventListener(window, ERPCLAW_CHOICE_EVENT"):]
    listener = listener[:listener.index("})\n")]
    for sends in ("submit", "fetch(", "prompt(", "sdk"):
        assert sends not in listener, sends


def test_the_placeholder_is_the_books_text(patched_tree):
    ui = _read(patched_tree, UI_EN)
    assert f'"ui.promptInput.placeholder.normal": "{PLACEHOLDER}",' in ui
    app = _read(patched_tree, APP_EN)
    assert f'"prompt.placeholder.normal": "{PLACEHOLDER}",' in app
    model = _read(patched_tree, COMPOSER_MODEL)
    assert ': ERPCLAW_PLACEHOLDER' in model
    own = _read(patched_tree, OWN_APP)
    assert f'ERPCLAW_PLACEHOLDER = "{PLACEHOLDER}"' in own
    for name in (UI_EN, APP_EN, COMPOSER_MODEL):
        assert "Ask anything" not in _read(patched_tree, name), name


def test_the_state_comes_from_the_app_and_the_books_never_the_words(patched_tree):
    """Rule 6: the welcome, the help card and the company read stored app
    state and a code field of the books' answers only."""
    own = _read(patched_tree, OWN_APP)
    imports = re.findall(r'^import .* from "([^"]+)"', own, flags=re.M)
    assert imports == ["solid-js"], imports
    assert "localStorage" in own
    # Who changes the state: the draft's send, the sign-in card's success,
    # the card store's answer and the help card's close; nobody else.
    callers: dict[str, list[str]] = {}
    for path in (patched_tree / APP).rglob("*.ts*"):
        rel = path.relative_to(patched_tree).as_posix()
        if rel.endswith(".test.ts") or rel == OWN_APP:
            continue
        text = path.read_text(encoding="utf-8")
        for name in ("erpclawNoteFirstMessage", "erpclawNoteSignIn", "erpclawNoteCompany",
                     "erpclawCloseHelpCard"):
            if re.search(rf"\b{name}\(", text) or re.search(rf"onClick={{{name}}}", text):
                callers.setdefault(name, []).append(rel)
    assert callers == {
        "erpclawNoteFirstMessage": [SCREEN],
        "erpclawNoteSignIn": [SIGN_IN],
        "erpclawNoteCompany": [CARD],
        "erpclawCloseHelpCard": [CHIP],
    }, callers
    sign_in = _read(patched_tree, SIGN_IN)
    success = sign_in[sign_in.index("if (!response.ok) {"):]
    assert success.index("signedIn(") < success.index("erpclawNoteSignIn()") < success.index("finish(true)")
    card = _read(patched_tree, CARD)
    assert 'erpclawNoteCompany(record["rows"])' in card


def test_the_header_holds_the_brand_and_the_chip_and_the_corner_box_only_without_it(patched_tree):
    titlebar = _read(patched_tree, TITLEBAR)
    assert "<ErpclawBrand />" in titlebar
    assert "<ErpclawBooksChip />" in titlebar
    chip = _read(patched_tree, CHIP)
    assert "watchBooksSession(setSession)" in chip
    assert "readBooksSession(booksFetch)" in chip
    assert "`Signed in to books as ${signed().name}`" in chip
    assert "{BOOKS_SIGN_OUT_LINE}" in chip
    for component in ('from "@opencode/ui/button"', 'from "@opencode/ui/card"'):
        assert component in chip, component
    sign_in = _read(patched_tree, SIGN_IN)
    assert sign_in.count("if (watchers.size > 0) return") == 2
    assert 'fetchBooks("/books/api/me", { method: "GET"' in sign_in
    # No new books route: the chip calls /books/api/me and /books/api/sign-out only.
    added = _added(PATCH, SIGN_IN) + _added(PATCH, CHIP)
    assert set(re.findall(r"/books/api/[a-z-]+", added)) == {"/books/api/me"}


def _link_modules(patched_tree: Path, src: Path) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def test_bun_own_app(patched_tree):
    """The app's suite: the state, the sign-in card with the header, the
    welcome, the brand, the chip and the help card."""
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    r = subprocess.run(
        [bun, "test", "--conditions=browser", "--isolate",
         "--preload", "./happydom.ts",
         "--preload", "./src/session/requests/books-inbox-tsx-preload.ts",
         "./src/session/requests/erpclaw-own-app.test.ts"],
        cwd=patched_tree / "packages" / "app", capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert f"{EXPECTED_APP_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


# ---------------------------------------------------------------------------
# Live: the built web app
# ---------------------------------------------------------------------------

def _all_scripts(base_url: str) -> list[bytes]:
    """The page and every same-origin script it loads, also the ones that
    load later (a script names the next ones by their path)."""
    status, html = _request(base_url + "/")
    assert status == 200, f"GET / gave {status}"
    bodies = [html]
    queue = [path for path in _same_origin_scripts(html) if path.endswith(".js")]
    seen: set[str] = set()
    while queue:
        path = queue.pop()
        if not path.startswith("/"):
            path = "/" + path.lstrip("./")
        if path in seen:
            continue
        seen.add(path)
        try:
            status, body = _request(base_url + path)
        except urllib.error.HTTPError:
            continue
        if status != 200:
            continue
        bodies.append(body)
        folder = path.rsplit("/", 1)[0]
        for match in re.finditer(rb'["\'`]((?:\./|/)?(?:assets/)?[A-Za-z0-9_.@-]+\.js)["\'`]', body):
            name = match.group(1).decode("utf-8", "replace")
            if name.startswith("/"):
                queue.append(name)
            elif name.startswith("assets/"):
                queue.append("/" + name)
            else:
                queue.append(folder + "/" + name.removeprefix("./"))
    return bodies


def test_built_page_and_scripts_hold_the_books_texts_and_none_they_replace(tmp_path):
    """The "Ask anything" placeholder and the animated logo's
    marks are gone from the built web app; the books texts are in it."""
    chat_path = _resolve_chat_binary()
    proc, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        bodies = _all_scripts(base_url)
        assert len(bodies) > 2, "the page references no script"
        blob = b"\n".join(bodies).decode("utf-8", "replace")
        # Teeth: the English dictionary and the new session's own module are in the scan.
        assert "Start next session in a new workspace" in blob
        for text in (PLACEHOLDER, "erpclaw-welcome", "erpclaw-books-chip", "erpclaw-help-card",
                     "Signed in to books as ", *EXAMPLES):
            assert text in blob, f"{text!r} is not in the built page"
        for text in GONE_TEXTS:
            assert text not in blob, f"{text!r} is in the built page"
    finally:
        _stop(proc)


BROWSER_SCRIPT = r"""
// Live check: the built web app as its own app. Reads env (OWN_URL,
// OWN_EXE, OWN_MODE, OWN_EXPECT) and prints one line "OWN-RESULT {...}".
// Mode "welcome": a new browser profile on the home page clicks New session.
// Mode "signin": a new browser profile opens a session whose card waits; the
// card's 401 opens the sign-in card; the person signs in.
import { chromium } from "@playwright/test"

const url = process.env.OWN_URL ?? ""
const exe = process.env.OWN_EXE ?? ""
const mode = process.env.OWN_MODE ?? ""
const expected = JSON.parse(process.env.OWN_EXPECT ?? "{}")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  const result: Record<string, unknown> = { ok: false, mode }
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    const page = await context.newPage()
    const origin = new URL(url).origin
    const pageerrors: string[] = []
    const sent: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    page.on("request", (req) => {
      const at = new URL(req.url())
      if (at.origin === origin && req.method() !== "GET") sent.push(`${req.method()} ${at.pathname}`)
    })
    const books: string[] = []
    page.on("response", (res) => {
      const at = new URL(res.url())
      if (at.origin === origin && at.pathname.startsWith("/books/")) books.push(`${res.status()} ${res.request().method()} ${at.pathname.replace(/cards\/[^/]+/, "cards/:token")}`)
    })
    Object.assign(result, { pageerrors, sent, books })
    const bodyText = async () => ((await page.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 40000)
    const count = (selector: string) => page.locator(selector).count()
    const storage = () => page.evaluate(() => ({
      firstRun: localStorage.getItem("erpclaw.firstRun"),
      firstSignIn: localStorage.getItem("erpclaw.firstSignIn"),
      helpCard: localStorage.getItem("erpclaw.helpCard"),
      company: localStorage.getItem("erpclaw.company"),
    }))
    const welcome = async () => {
      const box = page.locator('[data-component="erpclaw-welcome"]').first()
      await box.waitFor({ timeout: 60000 })
      return {
        name: await box.locator('[data-slot="erpclaw-welcome-name"]').innerText(),
        company: (await box.locator('[data-slot="erpclaw-welcome-company"]').allInnerTexts())[0] ?? null,
        line: (await box.locator('[data-slot="erpclaw-welcome-line"]').allInnerTexts())[0] ?? null,
        examples: await box.locator('[data-slot="erpclaw-welcome-example"]').allInnerTexts(),
        wordmarks: await count('[data-component="new-session-wordmark"], [data-slot="wordmark-box"]'),
      }
    }
    const brand = async () => ({
      name: await page.locator('[data-slot="erpclaw-brand-name"]').first().innerText(),
      company: (await page.locator('[data-slot="erpclaw-brand-company"]').allInnerTexts())[0] ?? null,
    })
    const newSession = async () => {
      await page.locator('button[aria-label="New session"]').first().click({ timeout: 60000 })
      await page.waitForURL(/\/new-session/, { timeout: 30000 })
    }

    if (mode === "welcome") {
      const info = page.waitForResponse((res) => {
        const at = new URL(res.url())
        return at.origin === origin && at.pathname === "/api/info" && res.status() === 200
      }, { timeout: 60000 })
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
      await info
      await newSession()
      const composer = page.locator('[contenteditable="true"]').first()
      await composer.waitFor({ timeout: 60000 })
      await page.locator('[data-action="composer-model"]').first().waitFor({ timeout: 60000 })
      result.first = await welcome()
      result.brand = await brand()
      const placeholder = page.getByText(expected.placeholder, { exact: true }).first()
      await placeholder.waitFor({ timeout: 30000 })
      result.placeholderShown = await placeholder.isVisible()
      result.bodyBefore = await bodyText()
      result.picker = await count('[data-action="composer-model"]')
      // A click on an example fills the input and sends nothing.
      const before = sent.length
      await page.locator('[data-slot="erpclaw-welcome-example"]').nth(expected.pick).click({ timeout: 10000 })
      await page.waitForFunction(
        (text: string) => ((document.querySelector('[contenteditable="true"]') as HTMLElement | null)?.innerText ?? "").trim() === text,
        expected.examples[expected.pick],
        { timeout: 10000 },
      )
      await page.waitForTimeout(1500)
      result.filled = ((await composer.innerText()) as string).trim()
      result.sentByClick = sent.slice(before)
      result.storageBefore = await storage()
      // The first message ends the first run: the next new session shows the
      // name only. Wait for the composer's own model first (the model's first show can race).
      await page.waitForFunction(
        () => /mock/i.test((document.querySelector('[data-slot="composer-controls"]') as HTMLElement | null)?.innerText ?? ""),
        undefined,
        { timeout: 60000 },
      ).catch(() => {})
      await composer.click()
      await page.keyboard.press("Enter")
      await page.waitForFunction(() => localStorage.getItem("erpclaw.firstRun") === "done", undefined, { timeout: 30000 })
      result.sentBySend = sent.slice(before)
      await page.waitForURL(/\/session\//, { timeout: 60000 }).catch(() => {})
      await newSession()
      result.later = await welcome()
      result.storageAfter = await storage()
    } else if (mode === "signin") {
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
      const dialog = page.locator('[role="dialog"][aria-label="Sign in to books"]')
      await dialog.waitFor({ timeout: 90000 })
      result.chipsBefore = await count('[data-component="erpclaw-books-chip"]')
      result.helpBefore = await count('[data-component="erpclaw-help-card"]')
      result.storageBefore = await storage()
      await dialog.locator('[name="name"]').fill(expected.name, { timeout: 10000 })
      await dialog.locator('[name="code"]').fill(expected.code, { timeout: 10000 })
      await dialog.locator('button[type="submit"]').click({ timeout: 10000 })
      const chipIn = page.locator('[data-component="erpclaw-books-chip"][data-state="in"]')
      await chipIn.waitFor({ timeout: 30000 })
      result.chip = await chipIn.locator('[data-slot="erpclaw-books-chip-name"]').innerText()
      result.signOutButton = await chipIn.locator('[data-action="erpclaw-books-sign-out"]').innerText()
      result.chipInHeader = await chipIn.evaluate((node) => node.closest('header[data-slot="titlebar-v2"]') !== null)
      result.cornerBoxes = await count('aside[aria-label="Books session"]')
      const help = page.locator('[data-component="erpclaw-help-card"]')
      await help.waitFor({ timeout: 30000 })
      result.helpCards = await help.count()
      result.helpText = await help.first().innerText()
      await page.locator('[data-slot="erpclaw-brand-company"]').first().waitFor({ timeout: 30000 })
      result.brand = await brand()
      // The read cards: one that holds more than its rows, one that does not.
      // Older turns page out of the DOM, so sweep from the bottom to the top
      // (as the display check does) until both titles were seen.
      const reads: Record<string, unknown> = {}
      await page.mouse.move(700, 400)
      for (let sweep = 0; sweep < 25 && Object.keys(reads).length < expected.reads.length; sweep++) {
        const visible = await page.evaluate((titles: string[]) =>
          Array.from(document.querySelectorAll('[data-component="erpclaw-books-result"][data-kind="read"]')).flatMap((node) => {
            const title = (node.querySelector('[data-slot="books-result-title"]') as HTMLElement | null)?.innerText ?? ""
            if (!titles.includes(title)) return []
            return [{
              title,
              details: Array.from(node.querySelectorAll("details")).map((d) => ({ slot: d.getAttribute("data-slot"), open: d.open })),
              tables: node.querySelectorAll('[data-slot="books-table"]').length,
              text: ((node as HTMLElement).innerText ?? "").slice(0, 2000),
            }]
          }), expected.reads)
        for (const card of visible) if (!(card.title in reads)) reads[card.title] = card
        if (Object.keys(reads).length >= expected.reads.length) break
        await page.mouse.wheel(0, -1500)
        await page.waitForTimeout(800)
      }
      result.reads = reads
      result.counter = await count('button[aria-label="Toggle session context"], button[aria-label="View context usage"]')
      result.counterText = (await page.locator('button[aria-label="Toggle session context"], button[aria-label="View context usage"]').allInnerTexts()).join(" | ")
      // Closed, the help card does not come back after a reload.
      await help.first().locator('[data-action="erpclaw-help-close"]').click({ timeout: 10000 })
      await help.first().waitFor({ state: "detached", timeout: 10000 })
      result.storageClosed = await storage()
      // The page again, as a reload: the app takes the chat password from the
      // address and drops it (entry.tsx), where a person's browser keeps it.
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
      await chipIn.waitFor({ timeout: 60000 })
      result.chipAfterReload = await chipIn.locator('[data-slot="erpclaw-books-chip-name"]').innerText()
      await page.locator('[data-component="erpclaw-books-result"]').first().waitFor({ timeout: 60000 })
      await page.waitForTimeout(2000)
      result.helpAfterReload = await count('[data-component="erpclaw-help-card"]')
      result.brandAfterReload = await brand()
      // A new session names the company too, and its composer keeps the
      // model picker (the dock holds the session's composer while a card waits).
      await newSession()
      result.welcome = await welcome()
      await page.locator('[data-action="composer-model"]').first().waitFor({ timeout: 60000 })
      result.picker = await count('[data-action="composer-model"]')
      // Sign out leaves the signed-out line; the chat stays open.
      await page.locator('[data-action="erpclaw-books-sign-out"]').first().click({ timeout: 10000 })
      const chipOut = page.locator('[data-component="erpclaw-books-chip"][data-state="out"]')
      await chipOut.waitFor({ timeout: 30000 })
      result.signedOut = await chipOut.innerText()
      result.bodyAfterSignOut = await bodyText()
      result.cornerBoxesAfter = await count('aside[aria-label="Books session"]')
      result.helpAfterSignOut = await count('[data-component="erpclaw-help-card"]')
    } else {
      throw new Error(`unknown mode ${mode}`)
    }
    result.ok = true
  } catch (error) {
    result.error = String((error as Error)?.stack ?? error).slice(0, 3000)
    try {
      const page = browser.contexts()[0]?.pages()[0]
      result.header = await page?.evaluate(() => (document.querySelector('header[data-slot="titlebar-v2"]')?.outerHTML ?? "").slice(-3000))
    } catch {}
  } finally {
    console.log("OWN-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main().catch((error) => {
  console.log("OWN-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, mode: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live-own.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["OWN_URL"] = url
    env["OWN_EXE"] = _chromium_exe()
    env["OWN_MODE"] = mode
    env["OWN_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live-own.ts"], cwd=work, capture_output=True,
                       text=True, timeout=600, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("OWN-RESULT "):] for line in out.splitlines()
             if line.startswith("OWN-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _home_url(chat) -> str:
    """The web app's home page with this run's password as auth token."""
    session = _session_url(chat, "x")
    return chat._base_url + "/?" + session.split("?", 1)[1]


def test_live_a_new_browser_shows_the_welcome_and_an_example_fills_the_input(tmp_path, monkeypatch):
    """A new browser profile: the welcome with its
    examples in place of the logo; a click fills the input and sends
    nothing; the input box reads the books text; the header names ERPClaw;
    the model picker stays; the first message ends the first run."""
    books, chat, _sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "welcome", [{"text": "Noted."}], monkeypatch)
    try:
        seen = _run_browser(_browser_dir(tmp_path), _home_url(chat), "welcome",
                            {"placeholder": PLACEHOLDER, "examples": EXAMPLES, "pick": 1})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        first = seen["first"]
        assert first["name"] == "ERPClaw", first
        assert first["company"] is None, first
        assert first["line"] and "nothing is saved until you say Yes" in first["line"], first
        assert first["examples"] == EXAMPLES, first
        assert first["wordmarks"] == 0, first
        assert seen["brand"] == {"name": "ERPClaw", "company": None}, seen["brand"]
        assert seen["placeholderShown"] is True
        for text in GONE_TEXTS[:1] + ("for commands", "for context"):
            assert text not in seen["bodyBefore"], text
        assert seen["picker"] >= 1
        # The click filled the input and sent nothing.
        assert seen["filled"] == EXAMPLES[1], seen["filled"]
        assert seen["sentByClick"] == [], seen["sentByClick"]
        assert seen["storageBefore"]["firstRun"] is None, seen["storageBefore"]
        # Enter sent it; the next new session shows the name only.
        assert any(item.startswith("POST /api/session") for item in seen["sentBySend"]), seen["sentBySend"]
        assert seen["storageAfter"]["firstRun"] == "done", seen["storageAfter"]
        later = seen["later"]
        assert later["name"] == "ERPClaw", later
        assert later["examples"] == [] and later["line"] is None, later
        assert later["wordmarks"] == 0, later
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_the_chip_and_the_help_card(tmp_path, monkeypatch):
    """After the first sign-in the header's chip names
    the person with Sign out, the help card shows once, the header and a
    new session name the company; closed and reloaded, the help card does
    not come back while the chip stays (GET /books/api/me); a sign-out
    shows the signed-out line. The picker and the token and cost counter
    stay."""
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "signin", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        page_token = pageclient.token_from_link(form["url"])
        assert page_token

        code = _mint_code(books, "owner")
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), "signin",
                            {"name": "owner", "code": code, "reads": []})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        # Before the sign-in: no chip and no help card.
        assert seen["chipsBefore"] == 0 and seen["helpBefore"] == 0, seen
        assert seen["storageBefore"]["firstSignIn"] is None, seen["storageBefore"]
        # The chip, in the header, in place of the corner box.
        assert seen["chip"] == "Signed in to books as owner", seen["chip"]
        assert seen["signOutButton"] == "Sign out", seen["signOutButton"]
        assert seen["chipInHeader"] is True
        assert seen["cornerBoxes"] == 0
        # The help card, once: what a card is, nothing before Yes, how to ask.
        assert seen["helpCards"] == 1, seen
        help_text = seen["helpText"]
        for mark in ("How ERPClaw works", "card", "before you press Yes", "Ask in your own words"):
            assert mark in help_text, (mark, help_text)
        # The header names ERPClaw and the company from the card's Company row.
        assert seen["brand"] == {"name": "ERPClaw", "company": COMPANY}, seen["brand"]
        # Kept: the model picker and the token and cost counter.
        assert seen["picker"] >= 1
        assert seen["counter"] >= 1, seen["counterText"]
        # Closed, the help card stays closed after a reload; the chip comes
        # back from GET /books/api/me.
        assert seen["storageClosed"]["helpCard"] == "closed", seen["storageClosed"]
        assert seen["storageClosed"]["firstSignIn"] == "done", seen["storageClosed"]
        assert seen["chipAfterReload"] == "Signed in to books as owner"
        assert seen["helpAfterReload"] == 0
        assert seen["brandAfterReload"] == {"name": "ERPClaw", "company": COMPANY}
        assert seen["welcome"]["company"] == COMPANY, seen["welcome"]
        # A sign-out leaves the signed-out line.
        assert seen["signedOut"] == SIGNED_OUT_LINE, seen["signedOut"]
        assert SIGNED_OUT_LINE in seen["bodyAfterSignOut"]
        assert "Signed in to books as" not in seen["bodyAfterSignOut"]
        assert seen["cornerBoxesAfter"] == 0 and seen["helpAfterSignOut"] == 0
        # Nothing was posted: the card still waits, and no answer went out.
        assert not any(item.endswith(("/yes", "/no", "/change")) for item in seen["sent"]), seen["sent"]
        # No books call was refused: /books/api/me is asked only with a books session.
        assert [call for call in seen["books"] if int(call.split(" ", 1)[0]) >= 400] == \
            ["401 GET /books/api/cards/:token"], seen["books"]
    finally:
        _stop_world(books, chat, mock_server, server_proc)
