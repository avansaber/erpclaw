"""The books card at a window height of 800: its three buttons stay whole.

At 1280 by 800 the dock card's buttons (No, Change something, Yes, go
ahead) were cut off at the bottom edge of the window. The card frame set
no height cap and no scroll, and its buttons sat at the end of a column
that only grew. The fix (patch 34) caps the frame's height, lets the
card's rows scroll inside the frame with a sign that more is below, and
keeps the buttons below the scroll area, always in view. The same module
draws the inbox panel's card, so the same rule holds there. On a tall
window, where everything already fits, nothing changes: no scroll bar
and no moved buttons.

Live checks need ``ERPCLAW_CHAT_PATH`` (the built program): with the
stand-in model and made-up books, a many-line invoice card is drawn in
the dock and in the inbox at 1280 by 800 and at 1280 by 1024, and the
browser measures each button against the viewport.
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

from test_books_card import (  # noqa: E402
    _browser_dir,
    _chromium_exe,
    _mint_code,
    _resolve_bun,
    _session_url,
    _start_world,
    _stop_world,
    _books_cookies,
)
from test_books_inbox import _inbox_url  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "34-erpclaw-books-card-height.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BUTTON_SLOTS = ("books-card-no", "books-card-change-open", "books-card-yes")

# A many-line invoice: its card carries one row per line, tall enough to
# push the buttons past the bottom of an 800-high window. The seed holds
# Copper Wire; the extra parts are added to the made-up books by
# _start_tall_card before the prompt.
# The six-line card fits a tall window whole (the tall guard); the
# eight-line card pushes its buttons past the bottom of an 800-high
# window (the small-window tests).
EXTRA_ITEMS = [f"Part {n:02d}" for n in range(2, 9)]


def _invoice_fields(lines: int) -> dict:
    return {
        "customer": "Acme Corporation",
        "items": [{"item": name, "quantity": "1"}
                  for name in ["Copper Wire", *EXTRA_ITEMS[:lines - 1]]],
    }

BROWSER_SCRIPT = r"""
// Live check: open the page at the given viewport height, wait for the
// books card and its three buttons, and measure each button against the
// viewport. Reads env (SMALLWIN_URL, SMALLWIN_EXE, SMALLWIN_HEIGHT,
// SMALLWIN_COOKIES) and prints "SMALLWIN-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.SMALLWIN_URL ?? ""
const exe = process.env.SMALLWIN_EXE ?? ""
const height = Number(process.env.SMALLWIN_HEIGHT ?? "800")
const cookies = JSON.parse(process.env.SMALLWIN_COOKIES ?? "[]")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height } })
    if (cookies.length > 0) await context.addCookies(cookies)
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    await page.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
    await page.waitForFunction(
      () => {
        const card = document.querySelector('[data-component="erpclaw-books-card"]')
        if (card === null) return false
        if (card.querySelector('[data-slot="books-card-loading"]') !== null) return false
        return ["books-card-no", "books-card-change-open", "books-card-yes"].every(
          (slot) => card.querySelector(`[data-slot="${slot}"]`) !== null,
        )
      },
      null,
      { timeout: 60000 },
    )
    const measureOnce = () => page.evaluate(() => {
      const card = document.querySelector('[data-component="erpclaw-books-card"]') as HTMLElement
      const box = (selector: string) => {
        const node = card.querySelector(selector) as HTMLElement | null
        if (node === null) return null
        const rect = node.getBoundingClientRect()
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, width: rect.width, height: rect.height }
      }
      const buttons = ["books-card-no", "books-card-change-open", "books-card-yes"].map((slot) => ({
        slot,
        ...(box(`[data-slot="${slot}"]`) ?? { top: -1, bottom: -1, left: -1, right: -1, width: 0, height: 0 }),
      }))
      const scrollerNode = card.querySelector('[data-slot="books-card-scroll"]') as HTMLElement | null
      const signNode = card.querySelector('[data-slot="books-card-more-below"]') as HTMLElement | null
      const detailsNode = card.querySelector('[data-slot="books-card-details"]') as HTMLDetailsElement | null
      const frameRect = card.getBoundingClientRect()
      return {
        viewportHeight: window.innerHeight,
        frame: { top: frameRect.top, bottom: frameRect.bottom, height: frameRect.height },
        buttons,
        question: box('[data-slot="books-card-question"]'),
        scroller: scrollerNode === null ? null : {
          clientHeight: scrollerNode.clientHeight,
          scrollHeight: scrollerNode.scrollHeight,
          scrollTop: scrollerNode.scrollTop,
          overflowY: getComputedStyle(scrollerNode).overflowY,
        },
        sign: signNode === null ? null : {
          text: (signNode.innerText ?? "").trim(),
          height: signNode.getBoundingClientRect().height,
        },
        detailsOpen: detailsNode === null ? null : detailsNode.open,
      }
    })
    // The dock grows to the card with a spring: measure only once the
    // frame and the buttons stop moving.
    let measured = await measureOnce()
    for (let attempt = 0; attempt < 12; attempt++) {
      await page.waitForTimeout(400)
      const again = await measureOnce()
      const settled =
        Math.abs(again.frame.top - measured.frame.top) < 1 &&
        Math.abs(again.frame.height - measured.frame.height) < 1 &&
        again.buttons.every((b, i) => Math.abs(b.top - measured.buttons[i].top) < 1 && Math.abs(b.bottom - measured.buttons[i].bottom) < 1)
      measured = again
      if (settled) break
    }
    console.log("SMALLWIN-RESULT " + JSON.stringify({ ok: true, pageerrors, measured }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("SMALLWIN-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def test_patch_34_caps_the_card_frame_only():
    """Patch 34 touches the shared draw module only, and the patches
    list names it after patch 26."""
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "34-erpclaw-books-card-height.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    # git shortens long names with "..."; the tail still names the file.
    assert len(files) == 1 and files[0].endswith("books-card-panel.tsx"), files
    assert "session/requests/" in files[0], files
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    assert text.index("26-erpclaw-due-work-line.patch") < text.index(PATCH.name)


def _resolve_bun_for_browser() -> str:
    return _resolve_bun()


def _measure(tmp_path: Path, url: str, cookies: list[dict], height: int) -> dict:
    bun = _resolve_bun_for_browser()
    work = _browser_dir(tmp_path)
    script = work / "live-small-window.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["SMALLWIN_URL"] = url
    env["SMALLWIN_EXE"] = _chromium_exe()
    env["SMALLWIN_HEIGHT"] = str(height)
    env["SMALLWIN_COOKIES"] = json.dumps(cookies)
    r = subprocess.run([bun, "live-small-window.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("SMALLWIN-RESULT "):] for line in out.splitlines()
             if line.startswith("SMALLWIN-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    assert data.get("pageerrors") == [], data.get("pageerrors")
    return data["measured"]


def _whole_buttons(measured: dict) -> bool:
    return all(
        button["height"] > 10
        and button["top"] >= 0
        and button["bottom"] <= measured["viewportHeight"] + 1
        for button in measured["buttons"]
    )


def _scrolled_with_sign(measured: dict) -> bool:
    scroller = measured.get("scroller")
    sign = measured.get("sign")
    return bool(
        scroller
        and sign
        and sign["height"] > 0
        and sign["text"]
        and scroller["scrollHeight"] > scroller["clientHeight"] + 4
        and scroller["overflowY"] in ("auto", "scroll")
    )


def _start_tall_card(tmp_path: Path, monkeypatch, tag: str, lines: int):
    from tests.support import pageclient

    world = _start_world(
        tmp_path, tag, [
            {"call": {"name": "books_create_invoice", "arguments": _invoice_fields(lines)}},
            {"text": ""},
        ], monkeypatch)
    books, chat, sid, mock_server, _public_url, server_proc = world
    from erpclaw_core import door

    owner = door.person(books.engines[0], "owner")
    for name in EXTRA_ITEMS[:lines - 1]:
        card = door.act(books.engines[0], "add_item", {
            "name": name, "price": "10.00", "unit": "each",
            "kind": "stock", "valuation_method": "fifo"}, owner, None)
        assert isinstance(card, dict) and card.get("kind") == "card", f"add {name}: {card!r}"
        posted = door.approve(books.engines[0], card["card_id"], card["digest"], owner)
        assert isinstance(posted, dict) and posted.get("kind") == "posted", f"add {name}: {posted!r}"
    stock_card = door.act(books.engines[0], "record_opening_stock", {
        "lines": [{"item": name, "warehouse": "Main Warehouse",
                   "quantity": "40", "rate": "9.00"} for name in EXTRA_ITEMS[:lines - 1]]}, owner, None)
    assert isinstance(stock_card, dict) and stock_card.get("kind") == "card", stock_card
    stocked = door.approve(books.engines[0], stock_card["card_id"], stock_card["digest"], owner)
    assert isinstance(stocked, dict) and stocked.get("kind") == "posted", stocked
    chat.prompt(sid, f"Create an invoice for Acme Corporation with {lines} lines.")
    from test_books_card import _wait_for_form

    form = _wait_for_form(chat)
    assert pageclient.token_from_link(form["url"])
    cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
    return world, cookies


def test_dock_card_buttons_are_whole_or_scrolled_at_800_high(tmp_path, monkeypatch):
    """At 1280 by 800 the three buttons are each whole inside the
    viewport, or the card's rows scroll inside its frame with the scroll
    sign shown. The Details fold stays folded."""
    world, cookies = _start_tall_card(tmp_path, monkeypatch, "small800dock", 8)
    books, chat, sid, mock_server, _public_url, server_proc = world
    try:
        measured = _measure(tmp_path, _session_url(chat, sid), cookies, 800)
        assert [b["slot"] for b in measured["buttons"]] == list(BUTTON_SLOTS), measured
        assert measured["detailsOpen"] is False, measured
        assert _whole_buttons(measured) or _scrolled_with_sign(measured), measured
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_dock_card_is_unchanged_on_a_tall_window(tmp_path, monkeypatch):
    """At 1280 by 1024 everything fits as before: the buttons are whole,
    in their row below the question, and no scroll bar or scroll sign
    shows."""
    world, cookies = _start_tall_card(tmp_path, monkeypatch, "small1024dock", 6)
    books, chat, sid, mock_server, _public_url, server_proc = world
    try:
        measured = _measure(tmp_path, _session_url(chat, sid), cookies, 1024)
        assert [b["slot"] for b in measured["buttons"]] == list(BUTTON_SLOTS), measured
        assert _whole_buttons(measured), measured
        no_button, change_button, yes_button = measured["buttons"]
        assert no_button["left"] < change_button["left"] < yes_button["left"], measured
        assert abs(no_button["top"] - yes_button["top"]) <= 2, measured
        question = measured.get("question")
        assert question is not None, measured
        assert no_button["top"] >= question["bottom"] - 1, measured
        scroller = measured.get("scroller")
        if scroller is not None:
            assert scroller["scrollHeight"] <= scroller["clientHeight"] + 1, measured
        sign = measured.get("sign")
        assert sign is None or sign["height"] == 0, measured
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_inbox_card_follows_the_same_rule(tmp_path, monkeypatch):
    """The inbox panel draws the same module: at 1280 by 800 its card's
    three buttons are each whole inside the viewport, or its rows scroll
    inside the frame with the scroll sign shown."""
    world, cookies = _start_tall_card(tmp_path, monkeypatch, "small800inbox", 8)
    books, chat, sid, mock_server, _public_url, server_proc = world
    try:
        measured = _measure(tmp_path, _inbox_url(chat), cookies, 800)
        assert [b["slot"] for b in measured["buttons"]] == list(BUTTON_SLOTS), measured
        assert measured["detailsOpen"] is False, measured
        assert _whole_buttons(measured) or _scrolled_with_sign(measured), measured
    finally:
        _stop_world(books, chat, mock_server, server_proc)
