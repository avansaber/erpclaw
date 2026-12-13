"""After a declined sign-in, the card comes back with its sign-in button.

The dock and the inbox draw a card through one store and one panel
(``createBooksCard`` in ``books-card.ts``, patch 10; ``BooksCardView`` in
``books-card-panel.tsx``, patch 13). On a 401 the store pauses and shows
the sign-in line while the sign-in card is open; a sign-in loads or
answers again by itself. A declined sign-in (Close) used to set the line
and stop the store, and the panel drew only that line: no way back but a
reload, or Dismiss, which declines the card.

Patch 31 changes that: a declined sign-in leaves the sign-in line with a
"Sign in to books" button. The button reopens the sign-in card; on
success a load runs again, or the answer the person first chose (Yes, No
or Change with its note kept) runs once. A second decline keeps the line
and the button. Nothing is declined, posted or superseded by closing the
sign-in card.

Patch 36 changes the run of the first answer: a sign-in never sends an
answer. An approval follows a fresh reading of the card, so after the
button's sign-in the card shows again (its buttons if it still waits, the
change box with its note kept) and the person answers again; only that
answer goes out. A Yes already sent, whose result was being checked,
still goes back to its check and is never resent. The tests below that
pinned the run of the first answer say so where they changed.

The bun suite of patch 31 (``books-card-sign-in-return.test.ts`` beside
``books-card.ts`` in a patched copy of the pinned source) holds one case
per bun test below. The live check needs ``ERPCLAW_CHAT_PATH`` (the built
program), the stand-in model and made-up books: a stand-in route answers
401 to the first Yes, the person closes the sign-in, then uses the
button and signs in through the web form: the card shows again with its
buttons and nothing was answered; the person's second Yes goes through.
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

from test_chatside_route_header import _resolve_source_dir  # noqa: E402

from _opencode_tree import make_tree, remove_tree  # noqa: E402
from test_books_card import (  # noqa: E402
    INVOICE_FIELDS,
    _browser_dir,
    _chromium_exe,
    _invoice_count,
    _mint_code,
    _resolve_bun,
    _session_url,
    _start_world,
    _stop_world,
    _wait_for_form,
)

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "31-erpclaw-card-sign-in-return.patch"
PATCH_BEFORE = "26-erpclaw-due-work-line.patch"
PATCHES_README = PATCHES / "README.md"

REQUESTS = "packages/app/src/session/requests"
BOOKS_CARD = f"{REQUESTS}/books-card.ts"
BOOKS_PANEL = f"{REQUESTS}/books-card-panel.tsx"
BUN_SUITE = f"{REQUESTS}/books-card-sign-in-return.test.ts"
BUN_PRELOAD = f"./src/session/requests/books-inbox-tsx-preload.ts"

SIGN_IN_LINE = "Sign in to answer this card. Your task is still here."
BUTTON_TEXT = "Sign in to books"


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _added(patch: Path) -> str:
    """Every added line of a patch."""
    return "\n".join(line[1:] for line in patch.read_text(encoding="utf-8").splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-signin-return-patched") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, "patch 31 is missing"
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def _link_modules(patched_tree: Path, src: Path) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def _run_bun_case(patched_tree: Path, pattern: str) -> str:
    """Run the one bun case whose name matches ``pattern`` on the patched tree."""
    assert (patched_tree / BUN_SUITE).is_file(), f"bun suite missing from patch 31: {BUN_SUITE}"
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=browser", "--isolate",
         "--preload", "./happydom.ts",
         "--preload", BUN_PRELOAD,
         "--test-name-pattern", pattern,
         f"./src/session/requests/books-card-sign-in-return.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert "1 pass" in out, out
    assert "0 fail" in out, out
    return out


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_31_names_only_the_card_store_the_shared_panel_and_its_bun_suite():
    """Patch 31 is present after patch 26, touches only the card store, the
    shared panel and its bun suite (no books server file), and the patches
    README names it after patch 26."""
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH_BEFORE in names and PATCH.name in names, names
    assert names.index(PATCH_BEFORE) < names.index(PATCH.name), names
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-card.ts", "books-card-panel.tsx",
                 "books-card-sign-in-return.test.ts"):
        assert name in r.stdout, r.stdout
    for name in ("packages/cli", "packages/core", "packages/server",
                 "books-sign-in.ts", "books-inbox"):
        assert name not in r.stdout, r.stdout
    added = _added(PATCH)
    assert f'BOOKS_CARD_SIGN_IN_BUTTON = "{BUTTON_TEXT}"' in added, added[:2000]
    assert 'data-slot="books-card-sign-in"' in added, added[:2000]
    readme = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in readme
    assert readme.index(PATCH_BEFORE) < readme.index(PATCH.name), readme


def test_the_button_waits_in_the_store_and_draws_from_the_one_panel(patched_tree):
    """On the patched tree: the store exposes the waited sign-in state and
    the again action, every declined sign-in path sets the state instead
    of stopping for good, and the one shared panel draws the button from
    it (the inbox draws the same panel, so there is no second copy)."""
    source = (patched_tree / BOOKS_CARD).read_text(encoding="utf-8")
    for mark in ("signInNeeded", "signInAgain", "pendingAnswer",
                 f'BOOKS_CARD_SIGN_IN_BUTTON = "{BUTTON_TEXT}"'):
        assert mark in source, mark
    # Each declined path still shows the sign-in line and now also leaves
    # the button waiting: load, answer, the second 401 after a sign-in,
    # and the checking loop of a Yes that got no answer.
    assert source.count("setSignInNeeded(true)") >= 4, source.count("setSignInNeeded(true)")
    for mark in ("const signInAgain = async", "await signIn.show(fetchBooks)"):
        assert mark in source, mark
    panel = (patched_tree / BOOKS_PANEL).read_text(encoding="utf-8")
    assert 'data-slot="books-card-sign-in"' in panel
    assert BUTTON_TEXT not in panel  # the text comes from the store's constant
    assert "BOOKS_CARD_SIGN_IN_BUTTON" in panel
    assert "store.signInAgain" in panel
    assert panel.count('data-slot="books-card-sign-in"') == 1
    # No second copy in the inbox route: it draws the shared panel only.
    route = (patched_tree / REQUESTS / "books-inbox-route.tsx").read_text(encoding="utf-8")
    assert "books-card-sign-in" not in route
    assert "BooksCardView" in route


# ---------------------------------------------------------------------------
# Bun: the store and the shared panel, beside books-card.ts in patch 31
# ---------------------------------------------------------------------------

def test_bun_a_declined_sign_in_on_load_keeps_a_sign_in_button(patched_tree):
    """401 on load, sign-in declined: the panel shows the sign-in line and
    the button. (Before patch 31: the line with no button.)"""
    _run_bun_case(patched_tree, "a declined sign-in on load keeps a sign-in button")


def test_bun_the_button_signs_in_and_loads_the_card(patched_tree):
    """Press the button, sign in: the card loads and the line clears.
    (Before patch 31: no button.)"""
    _run_bun_case(patched_tree, "the button signs in and loads the card")


# This case used to pin "the button's sign-in runs the first answer once".
# Patch 36: a sign-in never sends an answer (an approval follows a fresh
# reading of the card), so the sign-in shows the card again and only the
# person's own second answer goes out.
def test_bun_a_declined_sign_in_on_an_answer_keeps_the_card_and_the_sign_in_sends_none(patched_tree):
    """401 on Yes, declined, then the button and a sign-in: the card shows
    again with its buttons and nothing was answered; the person's second
    Yes goes through once. The same for No and Change (the change box
    keeps its note). (Before patch 31: no button; the Yes is lost unless
    reloaded.)"""
    _run_bun_case(patched_tree,
                  "a declined sign-in on an answer keeps the card, and the button's sign-in sends no answer")


def test_bun_a_declined_sign_in_while_a_yes_is_checked_resumes_the_check(patched_tree):
    """A 502 on Yes starts the check of its result (patch 28); the check
    meets a 401 and the sign-in is declined: the card keeps the line and
    the button, and the button's sign-in goes back to the check, draws
    posted and sends no second Yes."""
    _run_bun_case(patched_tree,
                  "a declined sign-in while a Yes is checked resumes the check and resends nothing")


# ---------------------------------------------------------------------------
# Live: the built program. The stand-in route answers 401 to the first
# Yes; the person closes the sign-in card, then uses the panel's button
# and signs in through the web form; the card shows again and the sign-in
# answered nothing; the person's second Yes goes through once.
# ---------------------------------------------------------------------------

BROWSER_SCRIPT = r"""
// Live check: a 401 on Yes opens the sign-in card; Close leaves the card
// drawn with the sign-in line and a "Sign in to books" button; the button
// reopens the sign-in card, and after the sign-in the card shows again
// with its buttons and no answer was sent; the person's second Yes goes
// through once. Reads env (RETURN_URL, RETURN_EXE, RETURN_EXPECT) and
// prints one line "RETURN-RESULT {...}" (counts and statuses only, never
// the card's path).
import { chromium } from "@playwright/test"

const url = process.env.RETURN_URL ?? ""
const exe = process.env.RETURN_EXE ?? ""
const expected = JSON.parse(process.env.RETURN_EXPECT ?? "{}") as {
  cardPath: string
  name: string
  codeOne: string
  codeTwo: string
  line: string
  button: string
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const context = await browser.newContext({ serviceWorkers: "block" })
    // The stand-in card route: GETs answer 401 while the browser holds no
    // books session and go to the books server once it does; the first
    // POST (the Yes) answers 401 as if the session had just expired, and
    // every later POST goes to the books server.
    const posts: Array<{ status: number }> = []
    let expireFirstPost = true
    await context.route(
      (address: URL) => address.pathname === expected.cardPath || address.pathname.startsWith(expected.cardPath + "/"),
      async (route: any) => {
        const method = route.request().method()
        if (method === "POST" && expireFirstPost) {
          expireFirstPost = false
          posts.push({ status: 401 })
          return route.fulfill({
            status: 401,
            contentType: "application/json",
            body: JSON.stringify({ error: "sign_in_needed" }),
          })
        }
        const response = await route.fetch()
        if (method === "POST") posts.push({ status: response.status() })
        return route.fulfill({ response })
      },
    )
    // GETs must 401 until signed in: wrap the card GETs the same way a
    // signed-out browser meets them, by holding back the session cookie
    // check on the route above for POST only; GETs of a session-less
    // browser reach the books server and answer 401 there.
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const dialog = page.locator('[role="dialog"][aria-label="Sign in to books"]')
    const card = page.locator('[data-component="erpclaw-books-card"]').first()
    await card.waitFor({ timeout: 30000 })
    // The first sign-in card (the card did not load yet): sign in, so the
    // real card loads and can be answered.
    await dialog.waitFor({ timeout: 90000 })
    await dialog.locator('[name="name"]').fill(expected.name, { timeout: 10000 })
    await dialog.locator('[name="code"]').fill(expected.codeOne, { timeout: 10000 })
    await dialog.locator('button[type="submit"]').click({ timeout: 10000 })
    await dialog.waitFor({ state: "detached", timeout: 30000 })
    const yes = card.locator('[data-slot="books-card-yes"]')
    await yes.waitFor({ timeout: 30000 })
    // The Yes: the stand-in answers 401, so the sign-in card opens again.
    await yes.click({ timeout: 10000 })
    await dialog.waitFor({ timeout: 30000 })
    const postsAfterYes = posts.length
    // The person closes the sign-in card: the card stays drawn with the
    // sign-in line and the button, and nothing was answered by closing.
    await dialog.locator('button[type="button"]', { hasText: "Close" }).click({ timeout: 10000 })
    await dialog.waitFor({ state: "detached", timeout: 30000 })
    const button = card.locator('[data-slot="books-card-sign-in"]')
    const buttonShown = await button.waitFor({ timeout: 15000 }).then(() => true, () => false)
    const buttonText = buttonShown ? await button.innerText().catch(() => "") : ""
    const lineShown = await card.locator('[data-slot="books-card-error"]', { hasText: expected.line }).count()
    const cardStillDrawn = await card.locator('[data-slot="books-card-yes"]').count()
    const postsAfterClose = posts.length
    // The button reopens the sign-in card; the sign-in through the web
    // form shows the card again and sends no answer.
    await button.click({ timeout: 10000 })
    await dialog.waitFor({ timeout: 30000 })
    await dialog.locator('[name="name"]').fill(expected.name, { timeout: 10000 })
    await dialog.locator('[name="code"]').fill(expected.codeTwo, { timeout: 10000 })
    await dialog.locator('button[type="submit"]').click({ timeout: 10000 })
    await dialog.waitFor({ state: "detached", timeout: 30000 })
    await card.locator('[data-slot="books-card-sign-in"]').waitFor({ state: "detached", timeout: 30000 })
    await yes.waitFor({ timeout: 30000 })
    await page.waitForTimeout(1500)
    const postsAfterSignIn = posts.length
    const lineAfterSignIn = await card.locator('[data-slot="books-card-error"]', { hasText: expected.line }).count()
    const yesAfterSignIn = await yes.count()
    // The person reads the card again and says Yes: that Yes posts.
    await yes.click({ timeout: 10000 })
    // The card settles as posted by that one Yes.
    const settledText = await card.locator('[data-slot="books-card-state"]').innerText({ timeout: 30000 }).catch(() => "")
    const result: Record<string, unknown> = {
      ok: true,
      pageerrors,
      postsAfterYes,
      postsAfterClose,
      postsAfterSignIn,
      lineAfterSignIn,
      yesAfterSignIn,
      buttonShown,
      buttonText: buttonText.trim(),
      lineShown,
      cardStillDrawn,
      posts: posts.map((post) => post.status),
      settledText: settledText.trim(),
      buttonAfter: await card.locator('[data-slot="books-card-sign-in"]').count(),
      cardText: ((await card.innerText().catch(() => "")) as string).slice(0, 3000),
    }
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


def _run_browser(work: Path, url: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live-sign-in-return.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["RETURN_URL"] = url
    env["RETURN_EXE"] = _chromium_exe()
    env["RETURN_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live-sign-in-return.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("RETURN-RESULT "):] for line in out.splitlines()
             if line.startswith("RETURN-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_close_then_sign_in_answers(tmp_path, monkeypatch):
    """Live browser run, the web form path: Close the sign-in on a card,
    then use the button and sign in: the card shows again with its
    buttons and the sign-in answered nothing; the person's own Yes then
    answers. (Before patch 31: no way back but reload or Dismiss.)"""
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "signreturn", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        token = pageclient.token_from_link(form["url"])
        assert token
        assert _invoice_count(books) == 0
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), {
            "cardPath": f"/books/api/cards/{token}",
            "name": "owner",
            "codeOne": _mint_code(books, "owner"),
            "codeTwo": _mint_code(books, "owner"),
            "line": SIGN_IN_LINE,
            "button": BUTTON_TEXT,
        })
        assert token not in json.dumps(seen)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        # The first Yes met a 401 and posted nothing; closing posted nothing.
        assert seen["postsAfterYes"] == 1 and seen["posts"][:1] == [401], seen
        assert seen["postsAfterClose"] == 1, seen
        # After Close: the card stays drawn with the line and the button.
        assert seen["cardStillDrawn"] == 1, seen
        assert seen["lineShown"] == 1, seen
        assert seen["buttonShown"] and seen["buttonText"] == BUTTON_TEXT, seen
        # This used to pin "the button's sign-in runs the first Yes once".
        # Patch 36: a sign-in never sends an answer (an approval follows a
        # fresh reading of the card). After the sign-in the card shows its
        # buttons, the line is gone and no POST went out.
        assert seen["postsAfterSignIn"] == 1, seen
        assert seen["lineAfterSignIn"] == 0 and seen["yesAfterSignIn"] == 1, seen
        # The person's second Yes: one real POST, the card settled, the
        # button is gone, one invoice exists.
        assert seen["posts"] == [401, 200], seen
        assert seen["buttonAfter"] == 0, seen
        assert "You said yes" in seen["settledText"], seen
        assert _invoice_count(books) == 1
    finally:
        _stop_world(books, chat, mock_server, server_proc)
