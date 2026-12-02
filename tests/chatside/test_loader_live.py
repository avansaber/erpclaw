"""The card, the inbox, the results and the 401 path, with the loader on.

Each test starts its books server with ``ERPCLAW_BOOKS_LOADER=on`` in the
env it passes to ``start_books_server`` (the default). Each stand-in
script calls ``books_load_tools`` with ``{"area": "invoices"}`` first, then
the tool. Each test checks that ``load_tools`` answers ``loaded`` and that
the next model request holds the area's tools, then the scenario:

(a) the card: Yes posts, and the receipt shows the document number;
(b) the inbox: an inbox approval settles through the status tool;
(c) the results: the read and the posted line are drawn;
(d) the 401 path: a wrong code shows the invalid sentence and no raw key.

Needs ``ERPCLAW_CHAT_PATH`` (the built program), Chromium and PostgreSQL,
as the live tests it mirrors.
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

import test_books_card as card_mod  # noqa: E402
import test_books_results as results_mod  # noqa: E402
import test_books_inbox as inbox_mod  # noqa: E402
import test_books_plain_texts as plain_mod  # noqa: E402

LOAD_INVOICES = {"call": {"name": "books_load_tools",
                          "arguments": {"area": "invoices"}}}


def _tool_names(request: dict) -> list[str] | None:
    """The tool names of one recorded model request, as chatcheck reads them."""
    try:
        from tests.support import chatcheck

        names = chatcheck.request_tool_names(request)
        if names is not None:
            return names
    except Exception:
        pass
    tools = request.get("tools") if isinstance(request, dict) else None
    if not isinstance(tools, list):
        return None
    names = []
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function") if isinstance(entry.get("function"), dict) else entry
        name = function.get("name")
        if isinstance(name, str):
            names.append(name)
    return names


def _assert_loader_on_path(mock_server, chat, sid: str) -> None:
    """The load answered ``loaded`` and the next request holds the area's tools."""
    raw = chat.raw_messages(sid)
    parts = card_mod._tool_parts(raw)
    loads = [json.loads(part["text"]) for part in parts
             if part["name"] == "books_load_tools"]
    assert loads, f"no books_load_tools answer in {parts!r}"
    for loaded in loads:
        assert loaded["kind"] == "loaded", loaded
        assert loaded["area"] == "invoices", loaded
    assert "create_invoice" in loads[0]["tools"], loads[0]
    with mock_server.lock:
        bodies = list(mock_server.requests)
    with_tools = [body for body in bodies
                  if isinstance(body.get("tools"), list) and body["tools"]]
    assert len(with_tools) >= 2, f"only {len(with_tools)} requests with tools"
    first = _tool_names(with_tools[0])
    second = _tool_names(with_tools[1])
    assert first is not None and second is not None
    assert "books_load_tools" in first, first
    assert "books_create_invoice" not in first, first
    assert "books_create_invoice" in second, second
    for tool in loads[0]["tools"]:
        assert f"books_{tool}" in second, (tool, second)


# ---------------------------------------------------------------------------
# (a) the card: Yes posts, and the receipt shows the document number
# ---------------------------------------------------------------------------

def test_live_loader_on_card_yes_posts_and_receipt_shows_number(tmp_path, monkeypatch):
    from tests.support import pageclient

    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    books, chat, sid, mock_server, _public_url, server_proc = card_mod._start_world(
        tmp_path, "concard", [
            dict(LOAD_INVOICES),
            {"call": {"name": "books_create_invoice",
                      "arguments": dict(card_mod.INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = card_mod._wait_for_form(chat)
        page_token = pageclient.token_from_link(form["url"])
        assert page_token
        cookies = card_mod._books_cookies(chat._base_url, "owner",
                                      card_mod._mint_code(books, "owner"))
        seen = card_mod._run_browser(card_mod._browser_dir(tmp_path),
                                card_mod._session_url(chat, sid),
                                "yes", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "You said yes" in (seen.get("stateText") or "")
        number = (seen.get("number") or "").strip()
        assert number.startswith("INV-2026-"), seen
        texts = [card["text"] for card in seen.get("cards", [])]
        assert any(number in text for text in texts), texts
        assert any("New ledger rows" in text for text in texts), texts
        assert any("1200" in text and "56.00" in text for text in texts), texts
        assert chat.wait_idle(sid, 120), "the turn did not end after Yes"
        parts = card_mod._tool_parts(chat.raw_messages(sid))
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"]
        assert len(posted) == 1, parts
        assert posted[0]["kind"] == "posted", posted[0]
        assert posted[0]["data"]["number"] == number, posted[0]
        assert card_mod._invoice_count(books) == 1
        _assert_loader_on_path(mock_server, chat, sid)
    finally:
        card_mod._stop_world(books, chat, mock_server, server_proc)


# ---------------------------------------------------------------------------
# (b) the inbox: an inbox approval settles through the status tool
# ---------------------------------------------------------------------------

def test_live_loader_on_inbox_approval_settles_via_status(tmp_path, monkeypatch):
    """Ana asks for a change only the owner may approve; the owner approves
    from the inbox; Ana's follow-up status settles posted in her chat."""
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    chat_path = inbox_mod._resolve_chat_binary()
    books, public_url, server_proc = inbox_mod._start_books(tmp_path, "coninbox", monkeypatch)
    inbox_mod._add_bookkeeper(books)
    ana_token = books.token_for("Ana")
    chat_ana = chat_owner = None
    mock_ana = mock_owner = None
    try:
        chat_ana, sid_ana, mock_ana = inbox_mod._start_chat(
            tmp_path, "ana", ana_token, [
                dict(LOAD_INVOICES),
                {"call": {"name": "books_create_invoice",
                          "arguments": dict(inbox_mod.INVOICE_FIELDS)}},
                {"text": ""},
                {"call": {"name": "books_get_approval_status", "arguments": {}}},
                {"text": ""},
            ], public_url, monkeypatch, chat_path)
        chat_owner, _sid_owner, mock_owner = inbox_mod._start_chat(
            tmp_path, "owner", books.token, [{"text": ""}],
            public_url, monkeypatch, chat_path)
        chat_ana.prompt(sid_ana, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        assert chat_ana.wait_idle(sid_ana, 120), "Ana's turn did not end"
        parts = inbox_mod._tool_parts(chat_ana.raw_messages(sid_ana))
        waits = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_create_invoice"]
        assert len(waits) == 1, parts
        assert waits[0]["kind"] == "card_waits", waits[0]
        assert waits[0]["waits_for"] == "another person", waits[0]

        owner_cookies = inbox_mod._books_cookies(chat_owner._base_url, "owner",
                                            inbox_mod._mint_code(books, "owner"))
        seen = inbox_mod._run_browser(inbox_mod._browser_dir(tmp_path), "phase1",
                                 inbox_mod._session_url(chat_ana, sid_ana),
                                 inbox_mod._inbox_url(chat_owner), [], owner_cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        inbox_mod._assert_nothing_refused(seen)
        assert seen.get("waitsForSeen") is True, seen
        before = seen.get("inboxCardsBefore", [])
        assert len(before) == 1, before
        assert before[0]["state"] == "waits", before
        assert "Needs your OK" in before[0]["text"], before
        assert "Yes, go ahead" in before[0]["buttons"], before
        assert "Acme Corporation" in before[0]["text"], before
        assert "You said yes" in (seen.get("inboxStateText") or ""), seen
        headings = seen.get("inboxHeadings", {})
        assert headings.get("waiting") == "Waiting for your OK", headings
        assert headings.get("done") == "Done today", headings
        after = seen.get("inboxCardsAfter", [])
        assert len(after) == 1, after
        assert after[0]["state"] == "posted", after
        assert "You said yes" in after[0]["text"], after
        assert after[0]["buttons"] == [], after
        done = seen.get("inboxDoneLines", [])
        assert len(done) == 1, done
        assert " — Done (" in done[0] and done[0].endswith(")"), done
        assert "sales invoice" in done[0], done

        chat_ana.prompt(sid_ana, "Did the invoice post? Check the status.")
        assert chat_ana.wait_idle(sid_ana, 120), "the status turn did not end"
        again = inbox_mod._tool_parts(chat_ana.raw_messages(sid_ana))
        status = [json.loads(part["text"]) for part in again
                  if part["name"] == "books_get_approval_status"]
        assert len(status) == 1, again
        assert status[0]["kind"] == "card_status", status[0]
        assert status[0]["status"] == "answered", status[0]
        assert status[0]["outcome"]["kind"] == "posted", status[0]
        assert inbox_mod._invoice_count(books) == 1
        _assert_loader_on_path(mock_ana, chat_ana, sid_ana)
    finally:
        inbox_mod._stop_chat(chat_ana, mock_ana) if mock_ana else None
        inbox_mod._stop_chat(chat_owner, mock_owner) if mock_owner else None
        inbox_mod._stop_books(books, server_proc)


# ---------------------------------------------------------------------------
# (c) the results: the read and the posted line are drawn
# ---------------------------------------------------------------------------

#: The page holds three books results here: the load's, the receipt and the
#: read. The timeline draws only the rows near the bottom and draws the load's
#: row when a scroll reaches it, so a card is found by its kind, never by its
#: place or by a count.
KINDS_SCRIPT = r"""
import { chromium } from "@playwright/test"

const url = process.env.KINDS_URL ?? ""
const exe = process.env.KINDS_EXE ?? ""
const kinds: string[] = JSON.parse(process.env.KINDS_WANT ?? "[]")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker, as in the other live checks of the chat page.
    const context = await browser.newContext({ serviceWorkers: "block" })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const infos: any[] = []
    for (const kind of kinds) {
      const card = page.locator(`[data-component="erpclaw-books-result"][data-kind="${kind}"]`).first()
      await card.waitFor({ timeout: 90000 })
      await card.scrollIntoViewIfNeeded({ timeout: 10000 })
      infos.push(await card.evaluate((node: HTMLElement) => ({
        kind: node.getAttribute("data-kind"),
        text: (node.innerText ?? "").slice(0, 4000),
        links: node.querySelectorAll("a").length,
        detailsOpen: Array.from(node.querySelectorAll("details")).map((d) => d.open),
        inGroup: node.closest('[data-component="collapsed-tool-group"]') !== null,
      })))
    }
    console.log("KINDS-RESULT " + JSON.stringify({ ok: true, pageerrors, infos }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("KINDS-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 2000) }))
  process.exit(1)
})
"""


def _cards_by_kind(work: Path, url: str, kinds: list[str]) -> dict:
    """The books results of these kinds on the chat page, each found by its kind."""
    script = work / "kinds.ts"
    script.write_text(KINDS_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["KINDS_URL"] = url
    env["KINDS_EXE"] = results_mod._chromium_exe()
    env["KINDS_WANT"] = json.dumps(kinds)
    r = subprocess.run([results_mod._resolve_bun(), "kinds.ts"], cwd=work, capture_output=True,
                       text=True, timeout=300, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("KINDS-RESULT "):] for line in out.splitlines()
             if line.startswith("KINDS-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_loader_on_read_and_posted_drawn(tmp_path, monkeypatch):
    """One read and one posted change, drawn from the tool result in the browser."""
    from tests.support import chatcheck, pageclient

    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    books, chat, sid, mock_server, public_url, server_proc = results_mod._start_world(
        tmp_path, "condraw", [
            dict(LOAD_INVOICES),
            {"call": {"name": "books_create_invoice",
                      "arguments": dict(results_mod.INVOICE_FIELDS)}},
            {"text": ""},
            {"call": {"name": "books_get_metric",
                      "arguments": {"metric": "receivables"}}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = chatcheck.wait_for_form(chat, set(), 120)
        assert form, "no approval form appeared for the invoice"
        page_token = pageclient.token_from_link(form["url"])
        answered = pageclient.Page(public_url).yes(page_token)
        assert answered.get("state") == "posted", answered
        assert chat.wait_idle(sid, 120), "the invoice turn did not end"
        chat.prompt(sid, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the read turn did not end"

        raw = chat.raw_messages(sid)
        parts = results_mod._tool_parts(raw)
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"]
        assert len(posted) == 1, parts
        assert posted[0]["kind"] == "posted", posted[0]
        number = posted[0]["data"]["number"]
        assert number.startswith("INV-2026-"), posted[0]
        reads = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_get_metric"]
        assert len(reads) == 1, parts
        assert reads[0]["kind"] == "read", reads[0]
        assert reads[0]["data"]["value"] == "56.00", reads[0]
        for text in results_mod._assistant_texts(raw):
            assert text.strip() == "", f"the model said: {text!r}"

        seen = _cards_by_kind(results_mod._browser_dir(tmp_path),
                              results_mod._session_url(chat, sid), ["posted", "read"])
        assert seen["pageerrors"] == [], seen["pageerrors"]
        infos = seen["infos"]
        for info in infos:
            assert info["inGroup"] is False, f"the {info['kind']} card sits folded in a group"
        kinds = sorted(info["kind"] for info in infos)
        assert "read" in kinds and "posted" in kinds, kinds
        read = next(info for info in infos if info["kind"] == "read")
        for mark in ("What was asked", "What ERPClaw returned", "receivables",
                     "56.00", "Acme Corporation"):
            assert mark in read["text"], read["text"]
        assert read["detailsOpen"] == [False], read
        receipt = next(info for info in infos if info["kind"] == "posted")
        for mark in (number, "56.00", "Done"):
            assert mark in receipt["text"], receipt["text"]
        for info in infos:
            assert info["links"] == 0, info
            assert page_token not in info["text"], info["kind"]
            assert "/a/" not in info["text"], info["kind"]
        _assert_loader_on_path(mock_server, chat, sid)
    finally:
        results_mod._stop_world(books, chat, mock_server, server_proc)


# ---------------------------------------------------------------------------
# (d) the 401 path: a wrong code shows the invalid sentence and no raw key
# ---------------------------------------------------------------------------

def test_live_loader_on_wrong_code_shows_invalid_sentence(tmp_path, monkeypatch):
    from tests.support import pageclient

    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    books, chat, sid, mock_server, _public_url, server_proc = card_mod._start_world(
        tmp_path, "con401", [
            dict(LOAD_INVOICES),
            {"call": {"name": "books_create_invoice",
                      "arguments": dict(card_mod.INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = card_mod._wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        seen = plain_mod._run_browser(card_mod._browser_dir(tmp_path),
                                card_mod._session_url(chat, sid),
                                {"name": "owner", "code": plain_mod.WRONG_CODE})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen.get("alertText") == plain_mod.INVALID_LINE, seen
        assert plain_mod.LEAD_LINE in (seen.get("dialogText") or ""), seen
        assert "invalid_sign_in" not in (seen.get("bodyText") or ""), seen
        assert plain_mod.WRONG_CODE not in (seen.get("alertText") or ""), seen
        # No wait_idle: the card still waits (no approval was given).
        _assert_loader_on_path(mock_server, chat, sid)
    finally:
        card_mod._stop_world(books, chat, mock_server, server_proc)
