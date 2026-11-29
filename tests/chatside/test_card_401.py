"""On a 401 from the card path, the card page asks for a sign-in
instead of loading forever.

The dock and the inbox draw a card through one store, ``createBooksCard`` in
``packages/app/src/session/requests/books-card.ts`` (patch 10). On a 401 the
store opened the sign-in card and waited for it before it set any line,
while its 5 s poll kept firing: each tick sent another GET, got another 401
and waited on the same sign-in card, and the page showed "Loading the card"
the whole time. Now, in ``load()``'s 401 branch (patch 10 only):

1. the poll pauses and the dock's sign-in line ("Sign in to answer this
   card. Your task is still here.") shows at once;
2. after a sign-in the line clears, the poll runs again and the card loads
   again by itself; a declined sign-in keeps the line and stops, as before;
3. any other error keeps today's behaviour.

The bun suite of the store's state change, ``card_401.test.ts`` beside
this file, is copied next to ``books-card.ts`` in a patched copy of the
pinned source when it runs; it is no part of a patch. The live check needs
``ERPCLAW_CHAT_PATH`` (the built program), the stand-in model and made-up
books: a stand-in card route answers 401 until the browser signs in, then
passes the GET to the books server (200).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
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
    _session_url,
    _start_world,
    _stop_world,
    _wait_for_form,
)

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "10-erpclaw-books-card.patch"
PATCH_BEFORE = "09-erpclaw-books-approval.patch"

REQUESTS = "packages/app/src/session/requests"
BOOKS_CARD = f"{REQUESTS}/books-card.ts"

BUN_SUITE = Path(__file__).resolve().parent / "card_401.test.ts"
BUN_SUITE_NAME = "erpclaw-card-401.test.ts"
EXPECTED_BUN_PASS = 5

SIGN_IN_LINE = "Sign in to answer this card. Your task is still here."
POLL_SECONDS = 5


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
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-card401-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_the_fix_is_in_patch_10_after_09():
    """Patch 10 is present, after the 09 patch it builds on, and holds the
    pause and the restart; the bun suite is no part of a patch."""
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH.name in names and PATCH_BEFORE in names, names
    assert names.index(PATCH_BEFORE) < names.index(PATCH.name), names
    added = _added(PATCH)
    for mark in ("if (pollTimer !== undefined) clearInterval(pollTimer)",
                 "if (!disposed && !stopped && pollTimer === undefined) "
                 "pollTimer = setInterval(pollTick, pollMs)",
                 "if (ok) restart()"):
        assert mark in added, mark
    for one in PATCHES.glob("*.patch"):
        assert BUN_SUITE_NAME not in one.read_text(encoding="utf-8"), one.name
    assert BUN_SUITE.is_file(), BUN_SUITE


def _load_401_branch(source: str) -> str:
    start = source.index("const load = async (reason:")
    end = source.index("\n  }\n", start)
    body = source[start:end]
    found = re.search(r"\n    if \(response\.status === 401\) \{\n(.*?)\n    \}\n", body, re.S)
    assert found, "no 401 branch in load()"
    return found.group(1)


def test_the_401_branch_shows_the_line_and_pauses_before_the_sign_in(patched_tree):
    """On the patched tree: in load()'s 401 branch the poll pauses and the
    sign-in line shows before the store waits on the sign-in card; a sign-in
    clears the line and restarts the poll before the card loads again; a
    declined sign-in keeps the line and stops."""
    source = (patched_tree / BOOKS_CARD).read_text(encoding="utf-8")
    branch = _load_401_branch(source)
    wait = branch.index("await signIn.show(fetchBooks)")
    for early in ("clearInterval(pollTimer)", "pollTimer = undefined",
                  "setError(BOOKS_CARD_SIGN_IN_LINE)", "setLoading(false)"):
        assert -1 < branch.index(early) < wait, early
    after = branch[wait:]
    ok = after.index("if (ok) {")
    refetch = after.index('await fetchBooks(base, { method: "GET"', ok)
    for step in ("setError(undefined)", "setLoading(!hasCard)"):
        assert ok < after.index(step, ok) < refetch, step
    assert after.index("if (ok) restart()") < ok
    declined = after[after.index("} else {", ok):]
    declined = declined[:declined.index("return")]
    for step in ("setError(BOOKS_CARD_SIGN_IN_LINE)", "setLoading(false)", "stop()"):
        assert step in declined, step
    # The restart is the poll's own interval; the line is the dock's own.
    assert "pollTimer = setInterval(pollTick, pollMs)" in branch
    assert f'export const BOOKS_CARD_SIGN_IN_LINE = "{SIGN_IN_LINE}"' in source


def _link_modules(patched_tree: Path, src: Path) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def test_bun_card_401_pauses_shows_the_line_and_loads_after_the_sign_in(patched_tree):
    """The bun suite of the store's state change, beside books-card.ts.

    A 401 shows the sign-in line at once and sends no GET while the sign-in
    card is open (a minute of ticks); a sign-in clears the line, shows
    Loading while the card loads again, draws it, and the poll runs again;
    a 401 on a poll of a shown card keeps the card; a declined sign-in keeps
    the line and stops; a 500 keeps the load-failed line and the poll.
    """
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    shutil.copyfile(BUN_SUITE, patched_tree / REQUESTS / BUN_SUITE_NAME)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=solid", "--isolate",
         "--preload", "../ui/test/solid-jsx.ts",
         "--preload", "./happydom.ts",
         f"./src/session/requests/{BUN_SUITE_NAME}"],
        cwd=app, capture_output=True, text=True, timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out
    assert " skip" not in out, out


# ---------------------------------------------------------------------------
# Live: the built program, a stand-in card route that answers 401 until the
# browser signs in, then 200 from the books server.
# ---------------------------------------------------------------------------

BROWSER_SCRIPT = r"""
// Live check: a 401 on the card path pauses the dock's poll and shows
// the sign-in line; after the sign-in the card loads and the poll runs
// again. Reads env (CARD401_URL, CARD401_EXE, CARD401_EXPECT) and prints one line
// "CARD401-RESULT {...}" (counts and statuses only, never the card's path).
import { chromium } from "@playwright/test"

const url = process.env.CARD401_URL ?? ""
const exe = process.env.CARD401_EXE ?? ""
const expected = JSON.parse(process.env.CARD401_EXPECT ?? "{}") as {
  cardPath: string
  name: string
  code: string
  line: string
  pauseMs: number
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker: the pin's own browser tests block them, and the
    // /sw.js fetch at start otherwise fails now and then on a loaded
    // machine, which the pageerror check would blame on the card.
    const context = await browser.newContext({ serviceWorkers: "block" })
    // The stand-in card route: every GET of this card answers 401 while
    // the browser holds no books session, and goes to the books server
    // once it does.
    const gets: Array<{ status: number; at: number }> = []
    await context.route(
      (address: URL) => address.pathname === expected.cardPath,
      async (route: any) => {
        if (route.request().method() !== "GET") return route.continue()
        const signed = (await context.cookies()).some((cookie: any) => cookie.name === "erpclaw_session")
        if (!signed) {
          gets.push({ status: 401, at: Date.now() })
          return route.fulfill({
            status: 401,
            contentType: "application/json",
            body: JSON.stringify({ error: "sign_in_needed" }),
          })
        }
        const response = await route.fetch()
        gets.push({ status: response.status(), at: Date.now() })
        return route.fulfill({ response })
      },
    )
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const dialog = page.locator('[role="dialog"][aria-label="Sign in to books"]')
    await dialog.waitFor({ timeout: 90000 })
    const card = page.locator('[data-component="erpclaw-books-card"]').first()
    await card.waitFor({ timeout: 30000 })
    const line = card.locator('[data-slot="books-card-error"]', { hasText: expected.line })
    const lineShown = await line.waitFor({ timeout: 15000 }).then(() => true, () => false)
    const lineText = lineShown ? await line.innerText().catch(() => "") : ""
    // Two poll intervals and more with the sign-in card open.
    const pauseStart = gets.length
    await page.waitForTimeout(expected.pauseMs)
    const pauseEnd = gets.length
    const loadingDuringPause = await card.locator('[data-slot="books-card-loading"]').count()
    const lineAfterPause = await line.count()
    const dialogOpenAfterPause = await dialog.count()
    // The person signs in on the sign-in card.
    await dialog.locator('[name="name"]').fill(expected.name, { timeout: 10000 })
    await dialog.locator('[name="code"]').fill(expected.code, { timeout: 10000 })
    await dialog.locator('button[type="submit"]').click({ timeout: 10000 })
    await dialog.waitFor({ state: "detached", timeout: 30000 })
    const yes = card.locator('[data-slot="books-card-yes"]')
    const cardLoaded = await yes.waitFor({ timeout: 30000 }).then(() => true, () => false)
    const signedIn = gets.length
    // The poll runs again: two more intervals.
    await page.waitForTimeout(expected.pauseMs)
    const result: Record<string, unknown> = {
      ok: true,
      pageerrors,
      statuses: gets.map((get) => get.status),
      gaps: gets.slice(1).map((get, i) => get.at - gets[i].at),
      lineShown,
      lineText,
      pauseStart,
      pauseEnd,
      loadingDuringPause,
      lineAfterPause,
      dialogOpenAfterPause,
      cardLoaded,
      signedIn,
      final: gets.length,
      lineAfterSignIn: await card.locator('[data-slot="books-card-error"]').count(),
      cardText: ((await card.innerText().catch(() => "")) as string).slice(0, 3000),
    }
    console.log("CARD401-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("CARD401-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live-card401.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["CARD401_URL"] = url
    env["CARD401_EXE"] = _chromium_exe()
    env["CARD401_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live-card401.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("CARD401-RESULT "):] for line in out.splitlines()
             if line.startswith("CARD401-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_a_401_pauses_the_poll_shows_the_line_and_the_card_loads_after_the_sign_in(
        tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "card401", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        token = pageclient.token_from_link(form["url"])
        assert token
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), {
            "cardPath": f"/books/api/cards/{token}",
            "name": "owner",
            "code": _mint_code(books, "owner"),
            "line": SIGN_IN_LINE,
            "pauseMs": (2 * POLL_SECONDS + 2) * 1000,
        })
        assert token not in json.dumps(seen)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        statuses = seen["statuses"]
        # 1. The line shows at once, in the dock, with no "Loading".
        assert seen["lineShown"], seen
        assert seen["lineText"].strip() == SIGN_IN_LINE, seen
        assert seen["loadingDuringPause"] == 0, seen
        assert seen["lineAfterPause"] == 1 and seen["dialogOpenAfterPause"] == 1, seen
        # The poll paused at the 401: no GET while the sign-in card is open.
        assert seen["pauseStart"] >= 1 and statuses[0] == 401, seen
        assert seen["pauseEnd"] == seen["pauseStart"], seen
        assert set(statuses[:seen["pauseEnd"]]) == {401}, seen
        # 2. After the sign-in the card loads by itself, without the line.
        assert seen["cardLoaded"], seen
        assert seen["lineAfterSignIn"] == 0, seen
        assert seen["signedIn"] > seen["pauseEnd"], seen
        assert statuses[seen["pauseEnd"]] == 200, seen
        # The poll runs again on its interval, every answer 200 now.
        assert seen["final"] > seen["signedIn"], seen
        assert set(statuses[seen["pauseEnd"]:]) == {200}, seen
        assert "Acme Corporation" in seen["cardText"], seen
    finally:
        _stop_world(books, chat, mock_server, server_proc)
