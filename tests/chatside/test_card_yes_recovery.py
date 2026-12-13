"""A Yes that gets a 5xx answer checks the result before it can say not saved.

When a Yes gets no answer at all, the card already keeps its buttons
disabled with "Checking the result. Do not answer again." and fetches
the card until the server gives a state, never resending the Yes. A
502 from the proxy is an answer, not a lost connection, so it used to
fall to the shared tail and show "Not saved. Try again." at once, even
when the Yes had already posted. Now a 5xx after Yes runs the same
check: the checking line, fetches until a state, the not-saved line
with the buttons back only when the card still waits, and the Yes is
never sent again. The signed-in retry of a Yes is the same. No keeps
today's behaviour. The inbox card shares this card store, so it takes
the same branch with no second copy.

Static checks and the ``bun`` suite beside the new test file run on a copy
of the pinned source with every patch applied in name order. The live
check needs ``ERPCLAW_CHAT_PATH`` (the built program): the Yes reaches
the made-up books and posts there, the answer back to the page is a
502, and the dock card still ends posted with no second Yes.
"""
from __future__ import annotations

import json
import os
import shutil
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
    _books_cookies,
    _browser_dir,
    _chromium_exe,
    _invoice_count,
    _mint_code,
    _session_url,
    _start_world,
    _stop_world,
    _tool_parts,
    _wait_for_form,
)

PATCH = REPO / "chatside" / "patches" / "28-erpclaw-card-yes-recovery.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BOOKS_CARD = "packages/app/src/session/requests/books-card.ts"
BOOKS_RECOVERY_TEST = "packages/app/src/session/requests/books-card-yes-recovery.test.ts"

CHECKING_LINE = "Checking the result. Do not answer again."
NOT_SAVED_LINE = "Not saved. Try again."


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _resolve_bun() -> str:
    cand = Path.home() / ".bun" / "bin" / "bun"
    if cand.is_file():
        return str(cand)
    found = shutil.which("bun")
    if found:
        return found
    pytest.skip("bun is missing: the card recovery bun test needs it")


def test_patch_exists_and_names_only_the_recovery_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "28-erpclaw-card-yes-recovery.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-card.ts", "books-card-yes-recovery.test.ts"):
        assert name in r.stdout, r.stdout
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    assert len(files) == 2, files
    for name in files:
        # git shortens long names with "..."; the tail still names the folder.
        assert "requests/" in name, name


def test_patches_readme_names_the_new_patch_after_the_due_work_line():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    before = text.index("26-erpclaw-due-work-line.patch")
    here = text.index(PATCH.name)
    assert before < here, "patch 28 must sit after patch 26"


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-recovery-clean") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    yield dst
    remove_tree(dst)


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-recovery-patched") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one.resolve())])
    yield dst
    remove_tree(dst)


def test_pin_knows_no_recovery_suite(clean_tree):
    assert not (clean_tree / BOOKS_RECOVERY_TEST).exists()


def test_the_card_checks_a_5xx_after_yes_in_the_patched_tree(patched_tree):
    card = (patched_tree / BOOKS_CARD).read_text(encoding="utf-8")
    assert CHECKING_LINE in card
    assert "verifyYes" in card
    assert "response.status >= 500" in card


def _link_modules(patched_tree, src) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def _run_bun_recovery(patched_tree, pattern: str) -> str:
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=solid", "--isolate",
         "--test-name-pattern", pattern,
         "--preload", "../ui/test/solid-jsx.ts",
         "--preload", "./happydom.ts",
         "./src/session/requests/books-card-yes-recovery.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert "1 pass" in out, out
    assert "0 fail" in out, out
    return out


def test_bun_yes_with_502_checks_and_draws_posted(patched_tree):
    """Yes gets a 502, the check then sees posted: the checking line
    with the buttons disabled during the check, posted drawn, one POST."""
    _run_bun_recovery(patched_tree, "draws posted")


def test_bun_yes_with_502_then_waits_returns_the_buttons(patched_tree):
    """Yes gets a 502, the check then sees waits: the not-saved line
    with the buttons back, after exactly one more fetch (the GET count
    pins that the check ran at all)."""
    _run_bun_recovery(patched_tree, "still waits returns the buttons")


def test_bun_no_with_502_keeps_todays_text(patched_tree):
    """No gets a 502: today's not-saved line at once, buttons back, and
    no fetch beyond the first load."""
    _run_bun_recovery(patched_tree, "No with a 502 keeps")


def test_bun_yes_retry_with_502_checks_and_resends_nothing(patched_tree):
    """The signed-in retry POST answers 502 after Yes: the check runs
    and no further Yes goes out (one POST before sign-in, one after)."""
    _run_bun_recovery(patched_tree, "signed-in retry of Yes checks")


# ---------------------------------------------------------------------------
# Live: the built program, made-up books. The Yes reaches the books
# server and posts there; the answer back to the page is a 502 (the
# proxy's failure shape). The dock card ends posted, with one Yes POST.
# ---------------------------------------------------------------------------

BROWSER_SCRIPT = r"""
// Live check: a Yes whose answer back is a 502 still ends posted on
// the dock card, with no second Yes. Reads env (RECOVERY_URL,
// RECOVERY_EXE, RECOVERY_COOKIES) and prints "RECOVERY-RESULT {...}".
//
// Each step waits for its event, bounded for a loaded machine: the Yes
// button, the Yes answer (the books' real answer, then the 502 handed
// to the page), then the card settling. The card settles on either
// "You said yes" or the not-saved line, whichever comes first, so a
// card that shows not-saved after the 502 fails here even if its poll
// draws posted a moment later. On a timeout the result names the step
// and what the card showed.
//
// The settled card lives only until the dock closes: the Yes that
// posts also makes the books server send its completion notice, the
// chat server settles the form and the dock closes, while the page
// still checks the 502 and draws the posted card. So the page itself
// keeps what the card draws (a mutation observer, from before the page
// loads): every state line and error line, and the card as it last
// showed "You said yes". The settle step waits for that record, never
// for the card to be on the page at one moment.
import { chromium } from "@playwright/test"

const url = process.env.RECOVERY_URL ?? ""
const exe = process.env.RECOVERY_EXE ?? ""
const cookies = JSON.parse(process.env.RECOVERY_COOKIES ?? "[]")

// The books may take long to post under load; Playwright's own fetch
// bound is 30 s, so it is named here. The page's bound covers it.
const YES_FETCH_MS = 120000
const YES_ANSWER_MS = 150000
const SETTLE_MS = 120000

function within<T>(promise: Promise<T>, ms: number, what: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${what}: none in ${ms} ms`)), ms)
  })
  return Promise.race([promise, late]).finally(() => clearTimeout(timer))
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  let step = "start"
  let cardTextNow: () => Promise<string> = async () => ""
  try {
    // No service worker, as in the other live card checks.
    const context = await browser.newContext({ serviceWorkers: "block" })
    if (cookies.length > 0) await context.addCookies(cookies)
    let yesPosts = 0
    let realStatus = 0
    let yesError = ""
    let answered: () => void = () => {}
    const yesAnswered = new Promise<void>((resolve) => { answered = resolve })
    // The Yes goes to the books server for real and posts there. The
    // answer back to the page is a 502 instead of the books answer.
    await context.route("**/books/api/cards/*/yes", async (route: any) => {
      if (route.request().method() !== "POST") return route.continue()
      yesPosts += 1
      try {
        const response = await route.fetch({ timeout: YES_FETCH_MS })
        realStatus = response.status()
        await route.fulfill({
          status: 502,
          contentType: "application/json",
          body: JSON.stringify({ error: "bad gateway" }),
        })
      } catch (error: any) {
        // realStatus stays 0, so the test fails on it with this error.
        yesError = String(error?.stack ?? error).slice(0, 1500)
        await route.abort().catch(() => {})
      } finally {
        answered()
      }
    })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.addInitScript(() => {
      const w = window as any
      w.__card = { states: [] as string[], errors: [] as string[], settled: null }
      const text = (node: Element | null) =>
        node === null ? "" : (((node as HTMLElement).innerText ?? node.textContent ?? "") as string).trim()
      const look = () => {
        const card = document.querySelector('[data-component="erpclaw-books-card"]')
        if (card === null) return
        const state = text(card.querySelector('[data-slot="books-card-state"]'))
        const error = text(card.querySelector('[data-slot="books-card-error"]'))
        if (state !== "" && !w.__card.states.includes(state)) w.__card.states.push(state)
        if (error !== "" && !w.__card.errors.includes(error)) w.__card.errors.push(error)
        if (state.includes("You said yes"))
          w.__card.settled = {
            state,
            number: text(card.querySelector('[data-slot="books-card-number"]')),
            text: text(card).slice(0, 6000),
          }
      }
      new MutationObserver(look).observe(document, { subtree: true, childList: true, characterData: true })
    })
    step = "open the session"
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    step = "the card"
    await page.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
    const card = page.locator('[data-component="erpclaw-books-card"]').first()
    cardTextNow = async () => ((await card.innerText({ timeout: 2000 }).catch(() => "")) as string).slice(0, 6000)
    step = "the Yes button"
    await card.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 90000 })
    await card.locator('[data-slot="books-card-yes"]').click({ timeout: 30000 })
    step = "the Yes answer"
    await within(yesAnswered, YES_ANSWER_MS, "the Yes answer")
    step = "the card settles"
    await page.waitForFunction(() => {
      const kept = (window as any).__card
      return kept.settled !== null || kept.errors.some((line: string) => line.includes("Not saved"))
    }, undefined, { timeout: SETTLE_MS })
    step = "read"
    const kept = await page.evaluate(() => (window as any).__card)
    const result: Record<string, unknown> = {
      ok: true,
      pageerrors,
      yesPosts,
      realStatus,
      yesError,
      stateText: kept.settled?.state ?? "",
      number: kept.settled?.number ?? "",
      cardText: kept.settled?.text ?? (await cardTextNow()),
      states: kept.states,
      errors: kept.errors,
    }
    console.log("RECOVERY-RESULT " + JSON.stringify(result))
  } catch (error: any) {
    // Read while the browser is still open: which step timed out and
    // what the card showed then.
    const cardText = await cardTextNow().catch(() => "")
    console.log("RECOVERY-RESULT " + JSON.stringify({
      ok: false, step, cardText, error: String(error?.stack ?? error).slice(0, 3000) }))
    process.exitCode = 1
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("RECOVERY-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, cookies: list) -> dict:
    bun = _resolve_bun()
    script = work / "live-recovery.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["RECOVERY_URL"] = url
    env["RECOVERY_EXE"] = _chromium_exe()
    env["RECOVERY_COOKIES"] = json.dumps(cookies)
    # Longer than the script's own bounds together, so a slow step is
    # reported by the script (its step and the card's text), not cut off.
    r = subprocess.run([bun, "live-recovery.ts"], cwd=work, capture_output=True,
                       text=True, timeout=600, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("RECOVERY-RESULT "):] for line in out.splitlines()
             if line.startswith("RECOVERY-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_yes_through_a_failing_proxy_recovers(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "recovery", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid), cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        # The Yes reached the books server (its real answer was 200);
        # the page only saw the 502.
        assert seen.get("realStatus") == 200, seen
        assert seen.get("yesPosts") == 1, seen
        assert "You said yes" in (seen.get("stateText") or ""), seen
        assert "Not saved" not in (seen.get("cardText") or ""), seen
        assert "Checking the result" not in (seen.get("cardText") or ""), seen
        number = (seen.get("number") or "").strip()
        assert number.startswith("INV-2026-"), seen
        assert chat.wait_idle(sid, 120), "the turn did not end after Yes"
        parts = _tool_parts(chat.raw_messages(sid))
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"]
        assert len(posted) == 1, parts
        assert posted[0]["kind"] == "posted", posted[0]
        assert posted[0]["data"]["number"] == number, posted[0]
        assert _invoice_count(books) == 1
    finally:
        _stop_world(books, chat, mock_server, server_proc)
