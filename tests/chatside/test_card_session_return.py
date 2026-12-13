"""The chat card comes back after any sign-in, in the app's own window or
through the web form.

The app's own sign-in window (outside the page) sets the books session
and sends the window event ``erpclaw-books-session-changed``. Nothing in
the page listened for it: the card kept its "Sign in to answer this
card" line, the chat's input stayed blocked, and only a new chat worked.
Patch 36 makes the one shared card panel (the dock and the inbox draw
it) read the card's current state on that event and when the window
becomes visible again; an open sign-in card closes at once on that
event, with no check on the page first (the app, not the page, may hold
the session, so the page may hold no cookie for it), and the card under
it reads its current state. And a sign-in never sends
an answer: after any sign-in the card shows again, and the person reads
it and answers again (a Yes already sent, whose result was being checked,
goes back to its check and is never resent).

The numbered tests: (1) the native event path; (2) the web form
path; (3) closing the sign-in, then a second try; (4) switching away and
back; (5) a card that expired while the sign-in was open; (6) zero
answers sent by a sign-in; and (7) the page's sign-in card still open
when the sign-in in the app's own window completes: it closes and the
card reads again. The live flows here carry 1, 3, 4, 5, 6 and 7; the web
form flow (2, 3, 6) is the live test of patch 31's file, changed to the
new rule. The bun suite beside the store holds the same flows on the
store and the panel, and the check of a Yes that goes back to its check.

Inside the Mac app (its web view's user agent holds the exact token
``ERPClawMac/``) the person signs in with the app's own button at the top
of the window, and the app ignores the web form. There the card's sign-in
line names that button, no web sign-in card (name and one-time code)
opens at all, whoever asks for it, and the card shows no sign-in button; the app's event after its
sign-in brings the card back. The numbered tests: (8) with the token the
line names the app's button and no form shows; (9) without it the web
form shows as today; (10) the token check is exact (this case and the
slash, nothing looser).

In a plain browser nothing sends the event, and the page's sign-in card
works as before (its own tests are unchanged).

The live checks need ``ERPCLAW_CHAT_PATH`` (the built program), the
stand-in model and made-up books. Headless Chromium never hides a page,
so the browser script sets the page's visibility state and sends
``visibilitychange`` itself, as a hidden window does.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import make_tree, remove_tree  # noqa: E402
from test_books_card import (  # noqa: E402
    INVOICE_FIELDS,
    _books_cookies,
    _browser_dir,
    _chromium_exe,
    _invoice_count,
    _mint_code,
    _resolve_bun,
    _session_url,
    _start_world,
    _stop_world,
    _tool_parts,
    _wait_for_form,
)
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "38-erpclaw-card-session-return.patch"
PATCH_BEFORE = "37-erpclaw-receipt-photo.patch"  # patch 38 applies after the receipt photo patch (both change the card panel)
PATCHES_README = PATCHES / "README.md"

REQUESTS = "packages/app/src/session/requests"
BUN_SUITE = f"{REQUESTS}/books-card-session-return.test.ts"
BUN_PRELOAD = "./src/session/requests/books-inbox-tsx-preload.ts"

EVENT = "erpclaw-books-session-changed"
SIGN_IN_LINE = "Sign in to answer this card. Your task is still here."
NATIVE_SIGN_IN_LINE = ("Sign in with the button at the top of the window to answer this card. "
                       "Your task is still here.")
MAC_APP_TOKEN = "ERPClawMac/"
# The Mac app's web view: the system's own agent with the app's name and
# version added at its end.
MAC_APP_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                 "(KHTML, like Gecko) ERPClawMac/1.1")
BUTTON_TEXT = "Sign in to books"
# The books server's outcome of an expired card, drawn in the timeline as
# the tool's result once the dock closes.
EXPIRED_OUTCOME = "The card was not answered in time. Nothing was saved."


def _added(patch: Path) -> str:
    """Every added line of a patch."""
    return "\n".join(line[1:] for line in patch.read_text(encoding="utf-8").splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def test_patch_38_and_its_bun_suite_on_the_patched_tree(tmp_path):
    """Patch 36 follows patch 35, touches only the card's app files and
    their bun suites (no books server, no chat server), and the README
    names it after 35. On the patched tree the bun suite of the store and
    the shared panel passes: (1, 4, 6) a declined sign-in, a return to the
    window while signed out, then the event: the buttons show and nothing
    is answered; (1, 5, 7) the event while the page's sign-in card is
    open closes it, and the card shows its buttons if it still waits, else
    its outcome (two cases); the event with no cookie on the page (the app,
    not the page, holds the session) closes it at once and the card comes
    back; the event while still signed out closes it too and the card
    keeps its sign-in line and button; a Yes whose result was being checked
    goes back to its check on the event and is never resent. Inside the Mac
    app the web sign-in card never opens, whoever asks for it. Inside the
    Mac app:
    (8) the card's first read, an answer and the check of a Yes each meet
    a 401, and each time the line names the app's button, no web form
    opens and no sign-in button shows, and the app's event brings the card
    back without an answer; (8, 9, 10) one case per user agent: the token
    gives the app's line, while a plain browser and each looser look-alike
    (no slash, a space, another case, another name, the chat program's own
    name) give the web form as today."""
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PATCH_BEFORE) + 1 == names.index(PATCH.name), names
    stat = subprocess.run(["git", "apply", "--stat", str(PATCH)], cwd=REPO,
                          capture_output=True, text=True, check=True).stdout
    for name in ("books-card.ts", "books-card-panel.tsx", "books-sign-in.ts",
                 "books-card-session-return.test.ts"):
        assert name in stat, stat
    for name in ("packages/cli", "packages/core", "packages/server", "books-inbox"):
        assert name not in stat, stat
    added = _added(PATCH)
    assert f'BOOKS_SESSION_CHANGED_EVENT = "{EVENT}"' in added
    assert '"visibilitychange"' in added
    # The Mac app is the exact token in the page's user agent: this case and
    # the slash, matched as it is (no lower-casing, no shorter name).
    assert f'BOOKS_MAC_APP_TOKEN = "{MAC_APP_TOKEN}"' in added
    assert "agent.includes(BOOKS_MAC_APP_TOKEN)" in added
    assert "toLowerCase" not in added and '"ERPClawMac"' not in added
    assert f'"{NATIVE_SIGN_IN_LINE}"' in added
    # Inside the Mac app the web sign-in card never opens, whoever asks.
    assert "if (booksInMacApp()) return Promise.resolve(false)" in added
    # The event closes an open sign-in card at once: no cookie check and
    # no call first.
    assert "      if (closed) return\n      finish(true)\n" in added
    assert 'if (closed || csrf() === "") return' not in added
    readme = PATCHES_README.read_text(encoding="utf-8")
    assert readme.index(PATCH_BEFORE) < readme.index(PATCH.name), readme

    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    bun = _resolve_bun()
    tree = tmp_path / "src"
    make_tree(tree, (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip(),
              sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    try:
        # The event is listened for in the one shared panel only: the
        # inbox route draws that panel, so it has no copy of its own.
        panel = (tree / REQUESTS / "books-card-panel.tsx").read_text(encoding="utf-8")
        assert "BOOKS_SESSION_CHANGED_EVENT" in panel and "store.recheck()" in panel
        route = (tree / REQUESTS / "books-inbox-route.tsx").read_text(encoding="utf-8")
        assert EVENT not in route and "BOOKS_SESSION_CHANGED_EVENT" not in route
        assert "BooksCardView" in route
        # Inside the Mac app the one panel draws no sign-in button (it
        # would open the web form); the store decides once per card.
        assert "store.signInNeeded() && !store.nativeSignIn()" in panel
        card = (tree / REQUESTS / "books-card.ts").read_text(encoding="utf-8")
        assert "const nativeSignIn = booksInMacApp()" in card
        for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                       for p in os.listdir(src / "packages")]]:
            link, target = tree / rel, src / rel
            if target.is_dir() and not link.exists():
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target)
        r = subprocess.run(
            [bun, "test", "--conditions=browser", "--isolate",
             "--preload", "./happydom.ts", "--preload", BUN_PRELOAD,
             f"./{BUN_SUITE.removeprefix('packages/app/')}"],
            cwd=tree / "packages" / "app", capture_output=True, text=True, timeout=240)
        out = r.stdout + r.stderr
        assert r.returncode == 0, f"bun test failed:\n{out}"
        assert "17 pass" in out and "0 fail" in out and " skip" not in out, out
    finally:
        remove_tree(tree)


# ---------------------------------------------------------------------------
# Live: the built program, the stand-in model, made-up books.
# ---------------------------------------------------------------------------

BROWSER_SCRIPT = r"""
// Live check of the card after a sign-in outside the page. Reads env
// (RETURN_URL, RETURN_EXE, RETURN_MODE, RETURN_EXPECT) and prints one line
// "RETURN-RESULT {...}" (counts, states and texts, never the card's path).
//
// The app's own sign-in window is played the way the app plays it: the
// books session's cookies go into the browser's jar, then the page gets
// the window event. Headless Chromium never hides a page, so a switch
// away and back sets the page's visibility state and sends the
// visibilitychange event itself, as a hidden window does.
import { chromium } from "@playwright/test"

const url = process.env.RETURN_URL ?? ""
const exe = process.env.RETURN_EXE ?? ""
const mode = process.env.RETURN_MODE ?? ""
const expected = JSON.parse(process.env.RETURN_EXPECT ?? "{}") as {
  cardPath: string
  event: string
  line: string
  nativeLine: string
  macAgent: string
  button: string
  expired: string
  cookiesOne: Array<Record<string, unknown>>
  cookiesTwo: Array<Record<string, unknown>>
  cookiesThree: Array<Record<string, unknown>>
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // Inside the Mac app the page has the app's web view user agent.
    const context = await browser.newContext({
      serviceWorkers: "block",
      ...(mode === "mac" ? { userAgent: expected.macAgent } : {}),
    })
    // Every request on the card's path, by method and status: an answer
    // is a POST, and a sign-in must send none.
    const cardCalls: Array<{ method: string; status: number }> = []
    await context.route(
      (address: URL) => address.pathname === expected.cardPath || address.pathname.startsWith(expected.cardPath + "/"),
      async (route: any) => {
        const response = await route.fetch()
        cardCalls.push({ method: route.request().method(), status: response.status() })
        return route.fulfill({ response })
      },
    )
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    // Every text the dock card's state line ever shows, and when the chat's
    // input comes back, kept by the page itself (the dock may close fast).
    // While the dock and the input swap places, both are drawn for a
    // moment (the input leaving as the card comes in, or the card leaving
    // as the input comes back): the input is back only once it is drawn
    // and the card is not.
    await page.addInitScript(() => {
      const w = window as any
      w.__states = [] as string[]
      w.__inputBackAt = 0
      const look = () => {
        for (const node of Array.from(document.querySelectorAll('[data-slot="books-card-state"]'))) {
          const text = ((node as HTMLElement).innerText ?? node.textContent ?? "").trim()
          if (text !== "" && !w.__states.includes(text)) w.__states.push(text)
        }
        if (
          w.__inputBackAt === 0 &&
          w.__cardSeen &&
          document.querySelector('[data-component="composer"]') !== null &&
          document.querySelector('[data-component="erpclaw-books-card"]') === null
        ) {
          w.__inputBackAt = Date.now()
        }
        if (document.querySelector('[data-component="erpclaw-books-card"]') !== null) w.__cardSeen = true
      }
      new MutationObserver(look).observe(document, { subtree: true, childList: true, characterData: true })
    })
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const dialog = page.locator('[role="dialog"][aria-label="Sign in to books"]')
    const card = page.locator('[data-component="erpclaw-books-card"]').first()
    const posts = () => cardCalls.filter((call) => call.method === "POST").length
    const switchAwayAndBack = () =>
      page.evaluate(() => {
        for (const state of ["hidden", "visible"]) {
          Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state })
          document.dispatchEvent(new Event("visibilitychange"))
        }
      })
    const sessionChanged = () =>
      page.evaluate((name: string) => window.dispatchEvent(new CustomEvent(name, { detail: {} })), expected.event)
    // The chat's input is back: drawn, with no card drawn beside it (see
    // the swap above).
    const inputBack = (timeout: number) =>
      page.waitForFunction(
        () =>
          document.querySelector('[data-component="composer"]') !== null &&
          document.querySelector('[data-component="erpclaw-books-card"]') === null,
        undefined,
        { timeout },
      )
    const look = async () => ({
      dialog: await dialog.count(),
      line: await card.locator('[data-slot="books-card-error"]', { hasText: expected.line }).count(),
      button: await card.locator('[data-slot="books-card-sign-in"]').count(),
      yes: await card.locator('[data-slot="books-card-yes"]').count(),
      posts: posts(),
    })
    // Inside the Mac app also the line that names the app's button, and
    // the web form's name and code fields anywhere on the page.
    const lookMac = async () => ({
      ...(await look()),
      nativeLine: await card.locator('[data-slot="books-card-error"]', { hasText: expected.nativeLine }).count(),
      fields: await page.locator('input[name="name"], input[name="code"]').count(),
    })
    const result: Record<string, unknown> = { ok: true, mode, pageerrors }

    await card.waitFor({ timeout: 90000 })
    // The page has no books session: the card's first read meets a 401
    // and the page's own sign-in card opens over it (not inside the Mac
    // app).
    if (mode !== "mac") await dialog.waitFor({ timeout: 90000 })

    if (mode === "mac") {
      // Inside the Mac app: the first read meets a 401; the line names the
      // app's button, and no web sign-in card opens.
      result.agentHasToken = await page.evaluate(() => navigator.userAgent.includes("ERPClawMac/"))
      await card.locator('[data-slot="books-card-error"]', { hasText: expected.nativeLine }).waitFor({ timeout: 90000 })
      await page.waitForTimeout(1500)
      result.signedOut = await lookMac()
      // Away and back while still signed out: still no form.
      await switchAwayAndBack()
      await page.waitForTimeout(1500)
      result.afterAwaySignedOut = await lookMac()
      // The app's own sign-in, then its event: the card shows its buttons.
      await context.addCookies(expected.cookiesOne as any)
      await sessionChanged()
      await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await page.waitForTimeout(1000)
      result.afterEvent = await lookMac()
      // The person's own Yes posts once; the chat's input comes back.
      await card.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      await inputBack(60000)
      result.afterYes = { posts: posts(), dialog: await dialog.count() }
    } else if (mode === "native") {
      // The page's sign-in card is open over the card. The event while
      // nobody signed in yet closes it at once; the card reads again and,
      // still signed out, shows its own sign-in line and button.
      await sessionChanged()
      await dialog.waitFor({ state: "detached", timeout: 30000 })
      await card.locator('[data-slot="books-card-sign-in"]').waitFor({ timeout: 30000 })
      await page.waitForTimeout(1000)
      result.eventSignedOut = await look()
      // The person opens the page's sign-in card again with that button,
      // then signs in in the app's own window while it is open. The app
      // holds the session: the page gets the session's own cookie only,
      // no csrf cookie it could read. The event closes that sign-in card
      // at once and the card shows its buttons.
      await card.locator('[data-slot="books-card-sign-in"]').click({ timeout: 10000 })
      await dialog.waitFor({ timeout: 30000 })
      await context.addCookies((expected.cookiesOne as any[]).filter((cookie) => cookie.name !== "erpclaw_csrf"))
      result.csrfOnPage = await page.evaluate(() => document.cookie.includes("erpclaw_csrf="))
      await sessionChanged()
      await dialog.waitFor({ state: "detached", timeout: 30000 })
      await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await page.waitForTimeout(1000)
      result.afterEventDialogOpen = await look()
      // The books session ends: the card's next poll meets a 401 and the
      // page's sign-in card opens; the person closes it: the line and the
      // button under the drawn card.
      await context.clearCookies()
      await dialog.waitFor({ timeout: 30000 })
      await dialog.locator('button[type="button"]', { hasText: "Close" }).click({ timeout: 10000 })
      await dialog.waitFor({ state: "detached", timeout: 30000 })
      await card.locator('[data-slot="books-card-sign-in"]').waitFor({ timeout: 15000 })
      result.afterClose = await look()
      // Away and back while still signed out: nothing changes and no
      // sign-in card opens.
      await switchAwayAndBack()
      await page.waitForTimeout(1500)
      result.afterAwaySignedOut = await look()
      // The person signs in in the app's own window while the page is
      // hidden; the page sees no event; the window shows again: the card
      // reads its state and shows its buttons.
      await page.evaluate(() => {
        Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" })
        document.dispatchEvent(new Event("visibilitychange"))
      })
      await context.addCookies(expected.cookiesTwo as any)
      await page.evaluate(() => {
        Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" })
        document.dispatchEvent(new Event("visibilitychange"))
      })
      await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await page.waitForTimeout(1000)
      result.afterAwayAndBack = await look()
      // The session ends again; the page's sign-in card is closed again
      // (the second try); the event while still signed out changes nothing.
      await context.clearCookies()
      await dialog.waitFor({ timeout: 30000 })
      await dialog.locator('button[type="button"]', { hasText: "Close" }).click({ timeout: 10000 })
      await dialog.waitFor({ state: "detached", timeout: 30000 })
      await card.locator('[data-slot="books-card-sign-in"]').waitFor({ timeout: 15000 })
      result.afterSecondClose = await look()
      await sessionChanged()
      await page.waitForTimeout(1500)
      result.afterEventSignedOut = await look()
      // The app's own sign-in and its event: the same card in the same
      // chat shows its buttons, and no answer was sent.
      await context.addCookies(expected.cookiesThree as any)
      await sessionChanged()
      await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await page.waitForTimeout(1000)
      result.afterEvent = await look()
      // The person reads the card and says Yes: it posts once, the card
      // resolves and the chat's input comes back.
      await card.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      await inputBack(60000)
      result.afterYes = { posts: posts() }
    } else if (mode === "expired") {
      // The page's sign-in card stays open while the card expires: the
      // books server settles the card, the dock closes and the chat's
      // input comes back. (The input drawn beside the incoming card while
      // the sign-in card opens is not back: the card still waits then.)
      result.dockWhenDialogOpened = await card.count()
      await inputBack(90000)
      result.dialogWhenInputBack = await dialog.count()
      // The person signs in in the app's own window, then the event: the
      // page's open sign-in card closes at once.
      await context.addCookies(expected.cookiesOne as any)
      await sessionChanged()
      await dialog.waitFor({ state: "detached", timeout: 30000 })
      await page.waitForTimeout(1500)
      result.dialogAfterEvent = await dialog.count()
      result.composer = await page.locator('[data-component="composer"]').count()
      result.posts = posts()
      result.expiredShown = await page.locator('[data-component="erpclaw-books-result"]', { hasText: expected.expired }).count()
    } else {
      throw new Error(`unknown mode: ${mode}`)
    }
    result.states = await page.evaluate(() => (window as any).__states)
    result.inputBack = await page.evaluate(() => (window as any).__inputBackAt > 0)
    result.cardCalls = cardCalls
    result.bodyText = ((await page.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 6000)
    console.log("RETURN-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("RETURN-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, mode: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live-session-return.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["RETURN_URL"] = url
    env["RETURN_EXE"] = _chromium_exe()
    env["RETURN_MODE"] = mode
    env["RETURN_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live-session-return.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("RETURN-RESULT "):] for line in out.splitlines()
             if line.startswith("RETURN-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _expect(token: str, chat, books) -> dict:
    return {
        "cardPath": f"/books/api/cards/{token}",
        "event": EVENT,
        "line": SIGN_IN_LINE,
        "nativeLine": NATIVE_SIGN_IN_LINE,
        "macAgent": MAC_APP_AGENT,
        "button": BUTTON_TEXT,
        "expired": EXPIRED_OUTCOME,
        "cookiesOne": _books_cookies(chat._base_url, "owner", _mint_code(books, "owner")),
        "cookiesTwo": _books_cookies(chat._base_url, "owner", _mint_code(books, "owner")),
        "cookiesThree": _books_cookies(chat._base_url, "owner", _mint_code(books, "owner")),
    }


def test_live_the_card_comes_back_after_a_sign_in_in_the_apps_own_window(tmp_path, monkeypatch):
    """Tests 1, 3, 4, 6 and 7, one flow in the dock. The card's first read
    meets a 401 and the page's sign-in card opens; the event while signed
    out closes it at once, and the card shows its sign-in line and button;
    that button opens it again; a sign-in in the app's own window that
    gives the page no csrf cookie, and its event, close it at once, and
    the card shows its buttons (7). The session ends and the
    page's sign-in card is closed: the line and the button; a switch away
    and back while signed out changes nothing; a sign-in in the app's own
    window while the page is hidden, then the page shown again: the
    buttons (4). The session ends and the sign-in card is closed again
    (3); the event while signed out changes nothing; a sign-in in the app's
    own window and its event: the same card in the same chat shows its
    buttons (1). No sign-in sent an answer (6); the person's own Yes posts
    once, the card resolves and the chat's input comes back."""
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "nativeback", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        token = pageclient.token_from_link(form["url"])
        assert token
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), "native",
                            _expect(token, chat, books))
        assert token not in json.dumps(seen)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        # The event while signed out: the page's sign-in card closed at
        # once; the card read again and shows its sign-in line and button;
        # it never loaded.
        assert seen["eventSignedOut"] == {"dialog": 0, "line": 1, "button": 1, "yes": 0, "posts": 0}, seen
        # The app's sign-in with that sign-in card open again, and no csrf
        # cookie on the page: it closed at once, and the card shows its
        # buttons; nothing answered.
        assert seen["csrfOnPage"] is False, seen
        buttons = {"dialog": 0, "line": 0, "button": 0, "yes": 1, "posts": 0}
        assert seen["afterEventDialogOpen"] == buttons, seen
        # The session ended and the sign-in card was closed: the card stays
        # drawn with the line and the button; away and back while signed
        # out changes nothing and opens no sign-in card.
        drawn_signed_out = {"dialog": 0, "line": 1, "button": 1, "yes": 1, "posts": 0}
        assert seen["afterClose"] == drawn_signed_out, seen
        assert seen["afterAwaySignedOut"] == drawn_signed_out, seen
        # Back from the app's sign-in window: the buttons, nothing answered.
        assert seen["afterAwayAndBack"] == buttons, seen
        # Closed again (the second try), then the event while signed out:
        # no change.
        assert seen["afterSecondClose"] == drawn_signed_out, seen
        assert seen["afterEventSignedOut"] == drawn_signed_out, seen
        # The app's sign-in and its event: the buttons, nothing answered.
        assert seen["afterEvent"] == buttons, seen
        # Only the person's own Yes went out, once; the card resolved and
        # the chat's input came back.
        assert seen["afterYes"] == {"posts": 1}, seen
        assert [call["status"] for call in seen["cardCalls"] if call["method"] == "POST"] == [200], seen
        assert any("You said yes" in text for text in seen["states"]), seen["states"]
        assert seen["inputBack"] is True, seen
        assert chat.wait_idle(sid, 120), "the turn did not end after the Yes"
        assert _invoice_count(books) == 1
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_inside_the_mac_app_the_line_names_the_apps_button(tmp_path, monkeypatch):
    """Tests 8 and 10, with 1 and 6, in the dock, with the user agent of the
    Mac app's web view. The card's first read meets a 401: the line names
    the app's button at the top of the window, no web sign-in card (name
    and one-time code) opens and no sign-in button shows, also after a
    switch away and back. The app's own sign-in and its event: the card
    shows its buttons, nothing answered; the person's own Yes posts once
    and the chat's input comes back. Without the token (9) the live flows
    above show the web form as today."""
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "macback", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        token = pageclient.token_from_link(form["url"])
        assert token
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), "mac",
                            _expect(token, chat, books))
        assert token not in json.dumps(seen)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen["agentHasToken"] is True, seen
        # Signed out inside the app: the app's line, no form, no button.
        native = {"dialog": 0, "line": 0, "nativeLine": 1, "fields": 0, "button": 0, "yes": 0, "posts": 0}
        assert seen["signedOut"] == native, seen
        assert seen["afterAwaySignedOut"] == native, seen
        # The app's sign-in and its event: the buttons, nothing answered.
        assert seen["afterEvent"] == {"dialog": 0, "line": 0, "nativeLine": 0, "fields": 0,
                                      "button": 0, "yes": 1, "posts": 0}, seen
        # Only the person's own Yes went out, once; no form ever showed.
        assert seen["afterYes"] == {"posts": 1, "dialog": 0}, seen
        assert [call["status"] for call in seen["cardCalls"] if call["method"] == "POST"] == [200], seen
        assert seen["inputBack"] is True, seen
        assert chat.wait_idle(sid, 120), "the turn did not end after the Yes"
        assert _invoice_count(books) == 1
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_a_card_that_expired_while_the_sign_in_was_open(tmp_path, monkeypatch):
    """Tests 5, 1 and 6: the page's sign-in card is open over a waiting
    card, and the card expires meanwhile (this server's cards live 25
    seconds). The books server settles the card: the dock closes, its
    outcome shows in the timeline (the books server's expiry text) and the
    chat's input comes back. A sign-in in the app's
    own window and its event then close the page's open sign-in card as
    signed in. No answer was sent and nothing posted."""
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "expiredback", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch, short_validity=True)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        token = pageclient.token_from_link(form["url"])
        assert token
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), "expired",
                            _expect(token, chat, books))
        assert token not in json.dumps(seen)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        # The sign-in card opened while the card still waited in the dock.
        assert seen["dockWhenDialogOpened"] == 1, seen
        # The card expired under the open sign-in card: its outcome shows
        # and the chat's input came back.
        assert seen["inputBack"] is True and seen["composer"] == 1, seen
        assert seen["expiredShown"] >= 1, seen
        # The app's sign-in and its event closed the page's sign-in card.
        assert seen["dialogWhenInputBack"] == 1, seen
        assert seen["dialogAfterEvent"] == 0, seen
        # No answer was sent; the books hold no invoice.
        assert seen["posts"] == 0, seen
        assert all(call["method"] != "POST" for call in seen["cardCalls"]), seen
        assert chat.wait_idle(sid, 120), "the turn did not end after expiry"
        parts = _tool_parts(chat.raw_messages(sid))
        old = [json.loads(part["text"]) for part in parts if part["name"] == "books_create_invoice"]
        assert len(old) == 1 and old[0]["kind"] == "too_old", parts
        assert _invoice_count(books) == 0
    finally:
        _stop_world(books, chat, mock_server, server_proc)
