"""A Books panel beside the conversation shows what the
books did in it.

One new patch on top, ``21-erpclaw-books-panel.patch``: on the right side of
the conversation a Books panel shows "Books changed" or "Books unchanged" in
this conversation and, for each document that a posted card touched in it,
its type, number, status and total. Its figures come only from the books
server's answers: the timeline's posted tool results (patch 11's parse) and
the posted card JSON that the dock fetched (patch 10's ``booksFetch``), never
from the model's text. A read adds nothing; cards answered outside this
conversation are not shown. The panel can be folded, and a reload keeps what
it shows for the conversation (this browser's local storage). It makes no new
request: no new books server read.

Static checks and the bun suite run on a copy of the pinned source with every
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
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_chatside_route_header import _resolve_source_dir  # noqa: E402
from test_books_card import _resolve_bun, _resolve_chat_binary  # noqa: E402
from test_books_display import (  # noqa: E402
    INVOICE_FIELDS,
    MADE_UP,
    _books_cookies,
    _browser_dir,
    _chromium_exe,
    _mint_code,
    _session_url,
    _start_serve,
    _start_world,
    _stop,
    _stop_world,
    _tool_parts,
)
from test_own_app import _all_scripts  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "21-erpclaw-books-panel.patch"
PATCH_20 = "20-erpclaw-own-app.patch"
PATCHES_README = PATCHES / "README.md"

APP = "packages/app/src"
SESSION_UI = "packages/session-ui"
MODEL = f"{SESSION_UI}/src/tools/erpclaw-books-panel.ts"
MODEL_TEST = f"{SESSION_UI}/src/tools/erpclaw-books-panel.test.ts"
SESSION_UI_PACKAGE = f"{SESSION_UI}/package.json"
VIEW = f"{APP}/session/erpclaw-books-panel.tsx"
SCREEN = f"{APP}/session/screen.tsx"
DOCK = f"{APP}/session/requests/session-elicitation-dock.tsx"
INBOX = f"{APP}/session/requests/books-inbox-route.tsx"
RESULTS_TS = f"{SESSION_UI}/src/tools/erpclaw-books-results.ts"
RESULTS_VIEW = f"{SESSION_UI}/src/tools/erpclaw-books-results-view.tsx"

PATCH_FILES = {MODEL, MODEL_TEST, SESSION_UI_PACKAGE, VIEW, SCREEN, DOCK}
NEW_FILES = {MODEL, MODEL_TEST, VIEW}

EXPECTED_BUN_PASS = 6

CHANGED = "Books changed"
UNCHANGED = "Books unchanged"
EXPENSE_FIELDS = {"amount": "45.00", "account": "Office Supplies"}


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _patch_files(patch: Path) -> list[str]:
    return re.findall(r"^diff --git a/(\S+) b/", patch.read_text(encoding="utf-8"), flags=re.M)


def _code(text: str) -> str:
    """The text without // comments, so a check reads code only."""
    return "\n".join(line.split("//", 1)[0] for line in text.splitlines())


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_21_comes_after_patch_20_and_the_readme_names_it():
    # After patch 20, not necessarily last: a later patch may follow it.
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PATCH.name) == names.index(PATCH_20) + 1, names
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    assert text.index(PATCH.name) > text.index(PATCH_20)


def test_patch_changes_only_its_files():
    assert set(_patch_files(PATCH)) == PATCH_FILES, sorted(_patch_files(PATCH))
    text = PATCH.read_text(encoding="utf-8")
    for name in NEW_FILES:
        assert f"--- /dev/null\n+++ b/{name}" in text, f"{name} is not a new file"
    # The read card's files stay with patches 11 and 18 (test_list_rows).
    assert not {RESULTS_TS, RESULTS_VIEW} & set(_patch_files(PATCH))


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-panel-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, [p.name for p in patches]
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def _read(tree: Path, name: str) -> str:
    return (tree / name).read_text(encoding="utf-8")


def test_figures_come_from_the_answers_json_only(patched_tree):
    """Rules 3 and 6: the panel reads the posted answer's data and the card's
    ledger by key, never a text field and never the model's words."""
    model = _code(_read(patched_tree, MODEL))
    for key in ("fields.number", "fields.total", "fields.amount", "posting.voucher_type",
                'card.state !== "posted"', "parseBooksResult(output)"):
        assert key in model, key
    for gone in (".text", '["text"]', "RegExp", ".match(", ".search(", "toLowerCase", "includes("):
        assert gone not in model, gone
    # The receipts are the finished books tool calls of the loaded messages.
    assert 'content.state.status !== "completed"' in model
    assert "isBooksTool(content.name)" in model


def test_the_panel_makes_no_request_and_sits_beside_the_conversation(patched_tree):
    model = _code(_read(patched_tree, MODEL))
    view = _code(_read(patched_tree, VIEW))
    for text in (model, view):
        for call in ("fetch(", "booksFetch", "useServerSDK", "sdk.", "/books/", "/api/"):
            assert call not in text, call
    screen = _read(patched_tree, SCREEN)
    frame = screen.index("<SessionPanelFrame raised>\n")
    panel = screen.index("<ErpclawBooksPanel")
    assert frame < panel < screen.index('<Show when={windowDragEnabled(platform)}>')
    assert "server.ctx.data.session.message.list(id)" in screen
    # The dock hands the card JSON it fetched to the panel (for a posted
    # card's ledger's voucher type) by an event, not an import: the dock's
    # bun tests (test_confirm_path) load the pin's session-ui, which has no panel.
    # The inbox, where cards are answered outside a conversation, hands over
    # nothing. Only a conversation's own receipts name its documents.
    dock = _read(patched_tree, DOCK)
    event = re.search(r'export const BOOKS_PANEL_CARD_EVENT = ("[^"]+")', model)
    assert event, "the session-ui module names no card event"
    assert f"const BOOKS_PANEL_CARD_EVENT = {event.group(1)}\n" in dock
    assert "window.dispatchEvent(new CustomEvent(BOOKS_PANEL_CARD_EVENT, { detail: { card } }))" in dock
    assert "if (typeof window !== \"undefined\") listenBooksCards(window, erpclawBooksPanel)" in model
    assert "erpclaw-books-panel" not in _code(dock)
    inbox = _read(patched_tree, INBOX)
    assert "erpclaw-books-panel" not in inbox and "BOOKS_PANEL_CARD_EVENT" not in inbox
    assert "erpclawBooksPanel.of(props.sessionID, booksResultsOf(props.messages))" in view
    package = json.loads(_read(patched_tree, SESSION_UI_PACKAGE))
    assert package["exports"]["./tools/erpclaw-books-panel"] == "./src/tools/erpclaw-books-panel.ts"


def _link_modules(patched_tree: Path, src: Path) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def test_bun_books_panel(patched_tree):
    """The panel's data: reads unchanged; a posted expense and a declined
    card give one document with the receipt's figures; the card's ledger names
    the type; a reload shows what was kept; the fold is kept."""
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    r = subprocess.run([bun, "test", "src/tools/erpclaw-books-panel.test.ts"],
                       cwd=patched_tree / SESSION_UI, capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


# ---------------------------------------------------------------------------
# Live: the built web app
# ---------------------------------------------------------------------------

def test_built_scripts_hold_the_panel(tmp_path):
    chat_path = _resolve_chat_binary()
    proc, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        blob = b"\n".join(_all_scripts(base_url)).decode("utf-8", "replace")
        for text in ("erpclaw-books-panel", CHANGED, UNCHANGED, "Fold the Books panel",
                     "erpclaw.booksPanel"):
            assert text in blob, f"{text!r} is not in the built page"
    finally:
        _stop(proc)


BROWSER_SCRIPT = r"""
// Live check: the Books panel. Reads env (PANEL_URL, PANEL_READS_URL,
// PANEL_EXE, PANEL_EXPECT, PANEL_COOKIES) and prints one line "PANEL-RESULT {...}".
// The conversation's first card (an expense) waits in the dock: Yes. Then a
// second message makes an invoice card: No. Then a reload, the fold, a reload
// while folded, and the conversation that only read.
import { chromium } from "@playwright/test"

const url = process.env.PANEL_URL ?? ""
const readsUrl = process.env.PANEL_READS_URL ?? ""
const exe = process.env.PANEL_EXE ?? ""
const expected = JSON.parse(process.env.PANEL_EXPECT ?? "{}")
const cookies = JSON.parse(process.env.PANEL_COOKIES ?? "[]")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  const result: Record<string, unknown> = { ok: false }
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })
    await context.addCookies(cookies)
    const page = await context.newPage()
    const origin = new URL(url).origin
    const pageerrors: string[] = []
    const books: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    page.on("response", (res) => {
      const at = new URL(res.url())
      if (at.origin === origin && at.pathname.startsWith("/books/"))
        books.push(`${res.status()} ${res.request().method()} ${at.pathname.replace(/cards\/[^/]+/, "cards/:token")}`)
    })
    Object.assign(result, { pageerrors, books })
    const panelRoot = page.locator('[data-component="erpclaw-books-panel"]').first()
    const panel = async () => {
      await panelRoot.waitFor({ timeout: 60000 })
      return await panelRoot.evaluate((root) => {
        const text = (selector: string, node: Element = root) => ((node.querySelector(selector) as HTMLElement | null)?.innerText ?? null)
        const box = root.getBoundingClientRect()
        const conversation = document.querySelector('[data-slot="session-timeline-scroll"]')?.getBoundingClientRect()
        return {
          state: root.getAttribute("data-state"),
          books: root.getAttribute("data-books"),
          line: text('[data-slot="erpclaw-books-panel-state"]'),
          documents: Array.from(root.querySelectorAll('[data-slot="erpclaw-books-panel-document"]')).map((item) => ({
            type: text('[data-slot="erpclaw-books-panel-type"]', item),
            number: text('[data-slot="erpclaw-books-panel-number"]', item),
            status: text('[data-slot="erpclaw-books-panel-status"]', item),
            total: text('[data-slot="erpclaw-books-panel-total"]', item),
          })),
          fold: root.querySelectorAll('[data-action="erpclaw-books-panel-fold"]').length,
          open: root.querySelectorAll('[data-action="erpclaw-books-panel-open"]').length,
          width: Math.round(box.width),
          rightOfConversation: conversation ? box.left >= conversation.right - 1 : null,
        }
      })
    }
    const dockCard = page.locator('[data-component="session-elicitation-dock"] [data-component="erpclaw-books-card"]').first()
    const waitingCard = async () => {
      await dockCard.locator('[data-slot="books-card-pill"]', { hasText: "Needs your OK" }).waitFor({ timeout: 90000 })
    }
    const receipt = page.locator('[data-component="erpclaw-books-result"][data-kind="posted"]').first()
    const storage = () => page.evaluate(() => ({
      state: localStorage.getItem("erpclaw.booksPanel"),
      folded: localStorage.getItem("erpclaw.booksPanel.folded"),
    }))

    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    await waitingCard()
    result.whileWaiting = await panel()
    // Yes on the expense card in the dock.
    await dockCard.locator('[data-slot="books-card-yes"]').click({ timeout: 30000 })
    await receipt.waitFor({ timeout: 90000 })
    await page.getByText(expected.firstReply, { exact: true }).first().waitFor({ timeout: 90000 })
    result.afterYes = await panel()
    result.receipt = (await receipt.innerText()).slice(0, 2000)
    // A second message makes an invoice card: No.
    const composer = page.locator('[contenteditable="true"]').first()
    await composer.waitFor({ timeout: 60000 })
    await composer.click()
    await page.keyboard.type(expected.secondMessage)
    await page.keyboard.press("Enter")
    await waitingCard()
    await dockCard.locator('[data-slot="books-card-no"]').click({ timeout: 30000 })
    await page.getByText(expected.secondReply, { exact: true }).first().waitFor({ timeout: 90000 })
    await page.waitForTimeout(1000)
    result.afterNo = await panel()
    result.storageAfterNo = await storage()
    // A reload: the dock's card JSON is gone; the panel shows the same.
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    await receipt.waitFor({ timeout: 90000 })
    await page.waitForTimeout(1500)
    result.afterReload = await panel()
    // Fold, and a reload keeps it folded.
    await panelRoot.locator('[data-action="erpclaw-books-panel-fold"]').click({ timeout: 10000 })
    await page.locator('[data-component="erpclaw-books-panel"][data-state="folded"]').waitFor({ timeout: 10000 })
    result.folded = await panel()
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    await receipt.waitFor({ timeout: 90000 })
    await page.waitForTimeout(1500)
    result.foldedAfterReload = await panel()
    await panelRoot.locator('[data-action="erpclaw-books-panel-open"]').click({ timeout: 10000 })
    await page.locator('[data-component="erpclaw-books-panel"][data-state="open"]').waitFor({ timeout: 10000 })
    result.openedAgain = await panel()
    // The conversation that only read.
    await page.goto(readsUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
    await page.locator('[data-component="erpclaw-books-result"][data-kind="read"]').first().waitFor({ timeout: 90000 })
    await page.waitForTimeout(1500)
    result.readsOnly = await panel()
    result.ok = true
  } catch (error) {
    result.error = String((error as Error)?.stack ?? error).slice(0, 3000)
  } finally {
    console.log("PANEL-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main().catch((error) => {
  console.log("PANEL-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, env_extra: dict) -> dict:
    bun = _resolve_bun()
    (work / "live-panel.ts").write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env.update(env_extra)
    env["PANEL_EXE"] = _chromium_exe()
    r = subprocess.run([bun, "live-panel.ts"], cwd=work, capture_output=True,
                       text=True, timeout=900, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("PANEL-RESULT "):] for line in out.splitlines()
             if line.startswith("PANEL-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _posted(parts: list[dict], name: str, kind: str) -> list[dict]:
    out = []
    for part in parts:
        if part["name"] != name:
            continue
        try:
            body = json.loads(part["text"])
        except ValueError:
            continue
        if body.get("kind") == kind:
            out.append(body)
    return out


def test_live_the_panel_after_a_posted_expense_and_a_declined_card(tmp_path, monkeypatch):
    """After a posted expense and a declined card in one
    conversation the panel shows one document with its number and total, and
    "Books changed"; the figures equal the receipt's. A conversation with
    reads only shows "Books unchanged". The panel folds, and a reload keeps
    what it shows for the conversation."""
    from tests.support import chatcheck

    first_reply = "The expense is recorded."
    second_reply = "The invoice was not saved."
    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "panel", [
            {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
            {"text": "Here is what customers owe."},
            {"call": {"name": "books_record_expense", "arguments": dict(EXPENSE_FIELDS)}},
            {"text": first_reply},
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": second_reply},
        ], monkeypatch, open_page=False)
    try:
        # A second conversation that only reads (the driver keeps one session
        # for each name it is given).
        reads_sid = chat.session("owner, reads only", {"providerID": "mock", "id": "mock-small"})
        assert reads_sid != sid
        chat.prompt(reads_sid, "How much do our customers owe us?")
        assert chat.wait_idle(reads_sid, 120), "the read turn did not end"
        # The first card of this conversation waits in the dock.
        chat.prompt(sid, "Record an expense of 45.00 for office supplies.")
        form = chatcheck.wait_for_form(chat, set(), 120)
        assert form, "no approval form appeared for the expense"
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), {
            "PANEL_URL": _session_url(chat, sid),
            "PANEL_READS_URL": _session_url(chat, reads_sid),
            "PANEL_COOKIES": json.dumps(cookies),
            "PANEL_EXPECT": json.dumps({
                "firstReply": first_reply,
                "secondReply": second_reply,
                "secondMessage": "Make an invoice for Acme Corporation: 2 x Copper Wire.",
            }),
        })
        assert seen["pageerrors"] == [], seen["pageerrors"]

        # The books server's own answers, as the chat stored them.
        parts = _tool_parts(chat.raw_messages(sid))
        posted = _posted(parts, "books_record_expense", "posted")
        assert len(posted) == 1, parts
        number = posted[0]["data"]["number"]
        total = posted[0]["data"]["amount"]
        assert number.startswith("EXP-") and total == "45.00", posted[0]
        assert len(_posted(parts, "books_create_invoice", "declined")) == 1, parts
        reads = _tool_parts(chat.raw_messages(reads_sid))
        assert [json.loads(part["text"])["kind"] for part in reads] == ["read"], reads

        # A card that waits adds nothing; the panel is on the right side.
        waiting = seen["whileWaiting"]
        assert waiting["state"] == "open" and waiting["books"] == "unchanged", waiting
        assert waiting["line"] == UNCHANGED and waiting["documents"] == [], waiting
        assert waiting["rightOfConversation"] is True, waiting
        assert waiting["fold"] == 1 and waiting["open"] == 0, waiting

        # Yes: one document, its figures the receipt's; the type is the
        # voucher type of the posted card's ledger.
        document = {"type": "supplier_expense", "number": number, "status": "posted", "total": total}
        after_yes = seen["afterYes"]
        assert after_yes["line"] == CHANGED and after_yes["books"] == "changed", after_yes
        assert after_yes["documents"] == [document], after_yes
        assert number in seen["receipt"] and total in seen["receipt"], seen["receipt"]

        # No on the second card: still one document, still changed.
        after_no = seen["afterNo"]
        assert after_no["line"] == CHANGED and after_no["documents"] == [document], after_no
        kept = json.loads(seen["storageAfterNo"]["state"])
        assert [entry[0] for entry in kept] == [sid], kept
        assert seen["storageAfterNo"]["folded"] is None

        # A reload shows the same, the type too (no card JSON in the page now).
        assert seen["afterReload"] == after_no, seen["afterReload"]

        # Folded, and kept folded across a reload; open again shows the same.
        for folded in (seen["folded"], seen["foldedAfterReload"]):
            assert folded["state"] == "folded" and folded["books"] == "changed", folded
            assert folded["documents"] == [] and folded["line"] is None, folded
            assert folded["fold"] == 0 and folded["open"] == 1, folded
            assert folded["width"] < waiting["width"], (folded, waiting)
        assert seen["openedAgain"] == after_no, seen["openedAgain"]

        # The conversation that only read: unchanged, and this conversation's
        # expense is not shown there.
        reads_only = seen["readsOnly"]
        assert reads_only["line"] == UNCHANGED and reads_only["books"] == "unchanged", reads_only
        assert reads_only["documents"] == [], reads_only

        # No new books read: only the card calls and the header's session check.
        paths = {call.split(" ", 1)[1] for call in seen["books"]}
        assert paths <= {"GET /books/api/cards/:token", "POST /books/api/cards/:token/yes",
                         "POST /books/api/cards/:token/no", "GET /books/api/me"}, seen["books"]
    finally:
        _stop_world(books, chat, mock_server, server_proc)
