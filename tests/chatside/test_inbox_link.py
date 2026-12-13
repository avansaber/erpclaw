"""The inbox control with its count, and the inbox sign-in words.

The chat page header carries a control beside the books chip: it reads
``GET /books/api/waiting`` through the one books fetch layer, only while
this browser holds the books session's csrf cookie, and shows
"Waiting for your OK (N)" with N the count of the cards that wait for
this person's OK: the ``others`` entries and this person's own ``mine``
entries that the answer does not mark ``approvable`` false (shown with
0, never hidden; no control when signed out). A press opens ``/inbox``.

A sign-in opened from the inbox list leads with "Sign in to see the
cards that wait for you."; ``show()`` takes that lead line as an
optional second argument and defaults to the card sentence, so a
sign-in opened from a card still leads with "Sign in to answer this
card. Your task is still here."

Static checks and the ``bun`` suite beside ``books-inbox-link.ts`` run
on a copy of the pinned source with every patch applied in name order.
The live check needs ``ERPCLAW_CHAT_PATH`` (the built program).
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

PATCH = REPO / "chatside" / "patches" / "29-erpclaw-inbox-link.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

LINK = "packages/app/src/session/requests/books-inbox-link.ts"
LINK_LINE = "packages/app/src/session/requests/books-inbox-link-control.tsx"
LINK_TEST = "packages/app/src/session/requests/books-inbox-link.test.ts"
SIGN_IN = "packages/app/src/session/requests/books-sign-in.ts"
INBOX = "packages/app/src/session/requests/books-inbox.ts"
CARD = "packages/app/src/session/requests/books-card.ts"
CHIP = "packages/app/src/shell/titlebar/erpclaw-books-chip.tsx"
TITLEBAR = "packages/app/src/shell/titlebar/titlebar.tsx"

CARD_SENTENCE = "Sign in to answer this card. Your task is still here."
LIST_SENTENCE = "Sign in to see the cards that wait for you."
INBOX_SIGN_IN_LINE = "Sign in to the books to see the inbox."

EXPECTED_BUN_PASS = 17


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
    pytest.skip("bun is missing: the inbox link bun test needs it")


def test_patch_exists_and_stays_inside_the_inbox_link_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "29-erpclaw-inbox-link.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-inbox-link.ts", "books-inbox-link-control.tsx",
                 "books-inbox-link.test.ts", "books-sign-in.ts",
                 "books-inbox.ts", "titlebar.tsx"):
        assert name in r.stdout, r.stdout
    # No books server, no engine, no CLI proxy, and none of the card,
    # due-work or chip files: the header already renders the chip, and
    # the link sits beside it in the titlebar.
    for name in ("packages/cli", "packages/core", "packages/server",
                 "books-card.ts", "books-card.test.ts", "books-due-work",
                 "erpclaw-books-chip.tsx", "routes.tsx", "layout.tsx"):
        assert name not in r.stdout, r.stdout
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    assert len(files) == 6, files
    for name in files:
        assert ("session/requests/" in name or "shell/titlebar/" in name), name


def test_patches_readme_names_the_new_patch_in_order():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    before = text.index("26-erpclaw-due-work-line.patch")
    here = text.index(PATCH.name)
    assert before < here, "patch 29 must sit after 26"


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-inbox-link-clean") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    yield dst
    remove_tree(dst)


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-inbox-link-patched") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def test_pin_knows_no_inbox_link(clean_tree):
    for rel in (LINK, LINK_LINE, LINK_TEST):
        assert not (clean_tree / rel).exists(), rel
    # The sign-in card file itself arrives with the card patches; on
    # the pin there is no lead-line parameter and no list sentence.
    sign_in_path = clean_tree / SIGN_IN
    sign_in = sign_in_path.read_text(encoding="utf-8") if sign_in_path.exists() else ""
    assert "leadLine" not in sign_in
    assert LIST_SENTENCE not in sign_in
    chip = (clean_tree / CHIP).read_text(encoding="utf-8") if (clean_tree / CHIP).exists() else ""
    assert "BooksInboxLink" not in chip


def test_patched_source_holds_the_inbox_link_store(patched_tree):
    src = (patched_tree / LINK).read_text(encoding="utf-8")
    for part in ("export function booksInboxLinkCount",
                 "export function booksInboxLinkText",
                 "export function createBooksInboxLink",
                 'BOOKS_INBOX_LINK_LOCATION = "/inbox"',
                 "BOOKS_INBOX_PATH", "booksInboxToken",
                 "booksFetch", "booksCsrf"):
        assert part in src, part
    # The inbox opens inside the app (the control's router opener), never
    # by a new page load: such a load carries no chat password, and the
    # chat server refuses it before the app starts.
    assert "window.location" not in src
    # Every books request goes through the one layer: no raw fetch() for
    # a books path in this module, and the waiting path is the inbox's.
    assert src.count("fetch(") == 0, src.count("fetch(")
    assert '"/books/api/waiting"' not in src, "the path comes from books-inbox.ts"
    assert (patched_tree / LINK_TEST).is_file()


def test_patched_line_draws_the_count_and_opens_the_inbox(patched_tree):
    line = (patched_tree / LINK_LINE).read_text(encoding="utf-8")
    for part in ('from "./books-inbox-link"', "BooksInboxLink",
                 "createBooksInboxLink", "erpclaw-inbox-link",
                 "store.count()", "store.open()",
                 'import { useNavigate } from "@solidjs/router"',
                 "useNavigate()", "navigate?.(BOOKS_INBOX_LINK_LOCATION)"):
        assert part in line, part
    assert "window.location" not in line
    assert "useServerSDK" not in line
    assert "useData" not in line
    assert line.count("fetch(") == 0, line.count("fetch(")
    text = (patched_tree / LINK).read_text(encoding="utf-8")
    assert '`Waiting for your OK (${count})`' in text


def test_patched_sign_in_takes_an_optional_lead_line(patched_tree):
    src = (patched_tree / SIGN_IN).read_text(encoding="utf-8")
    for part in ("show(fetchBooks: BooksFetch, leadLine?: string)",
                 f'BOOKS_SIGN_IN_INBOX_LEAD_LINE = "{LIST_SENTENCE}"',
                 f'BOOKS_SIGN_IN_LEAD_LINE = "{CARD_SENTENCE}"',
                 "lead.textContent ="):
        assert part in src, part
    # The default stays the card sentence: a caller that gives no lead
    # line (every card caller) draws exactly as before.
    assert "BOOKS_SIGN_IN_LEAD_LINE" in src


def test_patched_inbox_passes_its_lead_line(patched_tree):
    src = (patched_tree / INBOX).read_text(encoding="utf-8")
    assert "signIn.show(fetchBooks, BOOKS_SIGN_IN_INBOX_LEAD_LINE)" in src
    assert f'BOOKS_INBOX_SIGN_IN_LINE = "{INBOX_SIGN_IN_LINE}"' in src
    # The card store gives no lead line, so its sentence is unchanged.
    card = (patched_tree / CARD).read_text(encoding="utf-8")
    assert "signIn.show(fetchBooks, " not in card
    assert "signIn.show(fetchBooks)" in card


def test_patched_titlebar_shows_the_link_beside_the_chip(patched_tree):
    titlebar = (patched_tree / TITLEBAR).read_text(encoding="utf-8")
    assert "<BooksInboxLink />" in titlebar
    assert "<ErpclawBooksChip />" in titlebar
    assert titlebar.index("<BooksInboxLink />") < titlebar.index("<ErpclawBooksChip />")
    # The chip component itself is unchanged: it still reads only the
    # session, and the link beside it reads the waiting list.
    chip = (patched_tree / CHIP).read_text(encoding="utf-8")
    assert "BooksInboxLink" not in chip
    assert "ErpclawBooksChip" in chip


@pytest.fixture(scope="module")
def bun_result(patched_tree):
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=browser", "--isolate",
         "--preload", "./happydom.ts",
         "--preload", "./src/session/requests/books-inbox-tsx-preload.ts",
         "./src/session/requests/books-inbox-link.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out
    return out


def _bun_case(patched_tree, phrase: str) -> None:
    text = (patched_tree / LINK_TEST).read_text(encoding="utf-8")
    assert phrase in text, phrase


def test_bun_the_control_counts_what_waits_for_this_person_and_opens_the_inbox(
        patched_tree, bun_result):
    _bun_case(patched_tree, "the control counts what waits for this person and opens the inbox")


def test_bun_a_card_counts_for_its_approver_not_its_preparer(patched_tree, bun_result):
    _bun_case(patched_tree, "a card one person prepared counts for its approver, not for its preparer")


def test_bun_the_control_with_none_waiting_shows_zero(patched_tree, bun_result):
    _bun_case(patched_tree, "the control with none waiting shows zero")


def test_bun_the_inbox_sign_in_leads_with_the_list_sentence(patched_tree, bun_result):
    _bun_case(patched_tree, "the inbox sign-in leads with the list sentence")


def test_bun_the_card_sign_in_keeps_the_card_sentence(patched_tree, bun_result):
    _bun_case(patched_tree, "the card sign-in keeps the card sentence")


def test_patch_applies_after_the_other_patches(tmp_path, request):
    dst = tmp_path / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    request.addfinalizer(lambda: remove_tree(dst))
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])


# ---------------------------------------------------------------------------
# Live: made-up books, the built chat program, one browser context signed
# in as the owner. A card the owner prepared waits for the owner, so the
# header control shows (1); a press reaches /inbox.
# ---------------------------------------------------------------------------

LINK_BROWSER_SCRIPT = r"""
import { chromium } from "@playwright/test"

const sessionUrl = process.env.LINK_SESSION_URL ?? ""
const cookies = JSON.parse(process.env.LINK_COOKIES ?? "[]")
const exe = process.env.LINK_EXE ?? ""

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const ctx = await browser.newContext({ serviceWorkers: "block" })
    if (cookies.length > 0) await ctx.addCookies(cookies)
    const page = await ctx.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    const responses: string[] = []
    page.on("response", (res) => responses.push(`${res.request().method()} ${res.url()} -> ${res.status()}`))
    const result: Record<string, unknown> = { ok: true, pageerrors }
    await page.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
    const link = page.locator('[data-slot="erpclaw-inbox-link-count"]').first()
    await link.waitFor({ timeout: 90000 })
    result.linkText = ((await link.innerText().catch(() => "")) as string).trim()
    await link.click({ timeout: 10000 })
    await page.waitForFunction(() => location.pathname.includes("/inbox"), null, { timeout: 30000 })
    result.pathname = await page.evaluate(() => location.pathname)
    await page.waitForSelector('[data-slot="books-inbox-waiting-title"]', { timeout: 90000 })
    result.waitingTitle = await page.evaluate(() =>
      document.querySelector('[data-slot="books-inbox-waiting-title"]')?.textContent ?? "")
    // The inbox fetches its cards after its title shows: wait for the card (a real fault still times out to false).
    result.sawCard = await page.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 60000 })
      .then(() => true, () => false)
    result.responses = responses.slice(0, 3000)
    result.bodyText = ((await page.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 30000)
    console.log("LINK-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("LINK-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def test_live_the_control_reaches_the_inbox(tmp_path, monkeypatch):
    from test_books_inbox import (  # noqa: PLC0415
        _books_cookies,
        _browser_dir,
        _chromium_exe,
        _mint_code,
        _resolve_bun,
        _session_url,
        _start_books,
        _start_chat,
        _stop_books,
        _stop_chat,
    )

    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if not candidate.is_file():
            pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
        chat_path = str(candidate)
    else:
        pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")

    books, public_url, server_proc = _start_books(tmp_path, "link", monkeypatch)
    chat = None
    mock_server = None
    try:
        from erpclaw_core import door  # noqa: PLC0415

        engine = books.engines[0]
        owner = door.person(engine, "owner")
        card = door.act(engine, "add_customer",
                        {"name": "Beta Corporation"}, owner, None)
        assert isinstance(card, dict) and card.get("kind") == "card", card
        chat, sid, mock_server = _start_chat(
            tmp_path, "owner", books.token, [], public_url, monkeypatch, chat_path)
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        work = _browser_dir(tmp_path)
        script = work / "live-link.ts"
        script.write_text(LINK_BROWSER_SCRIPT, encoding="utf-8")
        env = dict(os.environ)
        env["LINK_SESSION_URL"] = _session_url(chat, sid)
        env["LINK_COOKIES"] = json.dumps(cookies)
        env["LINK_EXE"] = _chromium_exe()
        r = subprocess.run([_resolve_bun(), "live-link.ts"], cwd=work,
                           capture_output=True, text=True, timeout=400, env=env)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        found = [line[len("LINK-RESULT "):] for line in out.splitlines()
                 if line.startswith("LINK-RESULT ")]
        assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
        data = json.loads(found[-1])
        assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
        assert data.get("linkText") == "Waiting for your OK (1)", data
        assert "/inbox" in str(data.get("pathname", "")), data
        assert data.get("waitingTitle") == "Waiting for your OK", data
        assert data.get("sawCard") is True, data
        refused = [entry for entry in data.get("responses", [])
                   if str(entry).endswith(" -> 403")]
        assert refused == [], refused
    finally:
        if chat is not None and mock_server is not None:
            _stop_chat(chat, mock_server)
        _stop_books(books, server_proc)
