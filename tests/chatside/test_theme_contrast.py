"""Each text that the ERPClaw parts of the chat page draw can be read in the light and in the dark theme.

The page follows the computer's theme. Our parts of it took one colour from that theme and the other from a fixed
light look: the cards set a white ground and left their text to the theme (in the dark theme, the Details of an answer
card was white on cream), and the waiting page set dark text and left its ground to the theme (in the dark theme, its
headings were almost black on black). Now every part takes its text and its ground from one theme.

The proof is one page test through the built chat program, with the scripted model and made-up books on the SQLite
edition (no model key, no database server). It opens each part that the patches add (the title bar, the sign-in
card, the consent card before and after Yes, the answer card with Details open, a card before Yes in the chat, the
waiting page with a card before and after Yes and the list "Done today", the photo question and the photo notices),
in the light and in the dark theme, and measures the contrast of each visible text against the ground under it:
at least 4.5 to 1 for each.

Live checks need ``ERPCLAW_CHAT_PATH`` (the built program), Chromium and the pinned source with its packages
installed (for Playwright); without them the test is skipped.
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

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import (  # noqa: E402
    INVOICE_FIELDS,
    LIVE_TODAY,
    SEED_STEPS,
    SEED_TODAY,
    _browser_dir,
    _chromium_exe,
    _resolve_bun,
    _resolve_chat_binary,
    _session_url,
)
from test_books_inbox import _inbox_url  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "49-erpclaw-one-theme.patch"
PATCHES_README = PATCHES / "README.md"

#: The least contrast of a text against its ground (WCAG 2, level AA, normal text).
LEAST = 4.5

SCRIPT = [
    {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
    {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
    {"text": "The invoice is posted."},
    {"text": "Noted."},
]

BROWSER_SCRIPT = r"""
// Opens each ERPClaw part of the chat page, in the light and in the dark
// theme, and measures each visible text against the ground under it. Reads
// env (THEME_SESSION_URL, THEME_INBOX_URL, THEME_EXE, THEME_NAME, THEME_CODE)
// and prints "THEME-RESULT {...}".
import { chromium } from "@playwright/test"

const sessionUrl = process.env.THEME_SESSION_URL ?? ""
const inboxUrl = process.env.THEME_INBOX_URL ?? ""
const exe = process.env.THEME_EXE ?? ""
const person = process.env.THEME_NAME ?? ""
const code = process.env.THEME_CODE ?? ""

const PARTS = '[data-component^="erpclaw-"], form[aria-label="Sign in to books"], aside[aria-label="Books session"]'
const CARD = '[data-component="erpclaw-books-card"]'

// In the page: each visible text of the parts, its colour, the ground under
// it, and the contrast of the two.
function measureIn(selector: string) {
  const canvas = document.createElement("canvas")
  canvas.width = 1
  canvas.height = 1
  const ctx = canvas.getContext("2d", { willReadFrequently: true })!
  const rgba = (css: string): number[] => {
    ctx.clearRect(0, 0, 1, 1)
    ctx.fillStyle = "rgba(0, 0, 0, 0)"
    ctx.fillStyle = css
    ctx.fillRect(0, 0, 1, 1)
    const d = ctx.getImageData(0, 0, 1, 1).data
    return [d[0], d[1], d[2], d[3] / 255]
  }
  const over = (top: number[], below: number[]): number[] => {
    const a = top[3]
    return [top[0] * a + below[0] * (1 - a), top[1] * a + below[1] * (1 - a), top[2] * a + below[2] * (1 - a), 1]
  }
  const lum = (c: number[]) => {
    const one = (v: number) => {
      const s = v / 255
      return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)
    }
    return 0.2126 * one(c[0]) + 0.7152 * one(c[1]) + 0.0722 * one(c[2])
  }
  const ratio = (a: number[], b: number[]) => {
    const x = lum(a)
    const y = lum(b)
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
  }
  const splitLayers = (value: string): string[] => {
    const out: string[] = []
    let depth = 0
    let from = 0
    for (let i = 0; i < value.length; i++) {
      if (value[i] === "(") depth++
      else if (value[i] === ")") depth--
      else if (value[i] === "," && depth === 0) {
        out.push(value.slice(from, i))
        from = i + 1
      }
    }
    out.push(value.slice(from))
    return out
  }
  const dark = document.documentElement.dataset.colorScheme === "dark"
  const ground = (el: Element): { ground: number[]; fade: number } => {
    const chain: Element[] = []
    for (let at: Element | null = el; at; at = at.parentElement) chain.push(at)
    chain.reverse()
    let below = dark ? [18, 18, 18, 1] : [255, 255, 255, 1]
    let fade = 1
    for (const one of chain) {
      const style = getComputedStyle(one)
      below = over(rgba(style.backgroundColor), below)
      // A ground drawn as gradients (a button of the page's own kit): each
      // layer counts as the mean of its colours, the last layer lowest.
      const layers = style.backgroundImage === "none" ? [] : splitLayers(style.backgroundImage)
      for (const layer of layers.reverse()) {
        const stops = layer.match(/(?:rgba?|hsla?|oklch|oklab|lch|lab|color)\([^()]*\)/g) ?? []
        if (!layer.includes("gradient(") || stops.length === 0) continue
        const mean = [0, 0, 0, 0]
        for (const stop of stops) rgba(stop).forEach((v, i) => (mean[i] += v / stops.length))
        below = over(mean, below)
      }
      fade *= Number(style.opacity || "1")
    }
    return { ground: below, fade }
  }
  const css = (c: number[]) => `rgb(${c.slice(0, 3).map((v) => Math.round(v)).join(", ")})`
  const seen: { part: string; text: string; color: string; ground: string; ratio: number }[] = []
  const take = (el: Element, text: string, color: string, part: string) => {
    const { ground: under, fade } = ground(el)
    const raw = rgba(color)
    const shown = over([raw[0], raw[1], raw[2], raw[3] * fade], under)
    seen.push({ part, text: text.slice(0, 60), color: css(shown), ground: css(under), ratio: Math.round(ratio(shown, under) * 100) / 100 })
  }
  for (const root of Array.from(document.querySelectorAll(selector))) {
    const part = root.getAttribute("data-component") ?? root.getAttribute("aria-label") ?? root.tagName
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = (node.textContent ?? "").trim()
      const el = node.parentElement
      if (!text || !el) continue
      if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue
      const range = document.createRange()
      range.selectNodeContents(node)
      const box = range.getBoundingClientRect()
      if (box.width < 1 || box.height < 1) continue
      // A control that cannot be used now is exempt, as WCAG says.
      const control = el.closest("button, input, textarea, select")
      if (control && (control as HTMLButtonElement).disabled) continue
      take(el, text, getComputedStyle(el).color, part)
    }
    for (const field of Array.from(root.querySelectorAll("input, textarea"))) {
      const input = field as HTMLInputElement
      if (!input.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) || input.disabled) continue
      if (input.value) take(input, input.value, getComputedStyle(input).color, part)
      else if (input.placeholder) take(input, input.placeholder, getComputedStyle(input, "::placeholder").color, part)
    }
  }
  return seen
}

const results: Record<string, unknown>[] = []

async function measure(page: any, stage: string, needs: string[]) {
  for (const scheme of ["light", "dark"]) {
    await page.emulateMedia({ colorScheme: scheme })
    await page.waitForFunction((want: string) => document.documentElement.dataset.colorScheme === want, scheme, { timeout: 10000 })
    await page.waitForTimeout(300)
    const texts = (await page.evaluate(measureIn, PARTS)) as { text: string }[]
    const all = texts.map((one) => one.text).join("\n")
    const missing = needs.filter((want) => !all.includes(want))
    results.push({ stage, scheme, texts, missing })
  }
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker, as in the other page tests of the chat program.
    const context = await browser.newContext({ serviceWorkers: "block", viewport: { width: 1280, height: 1000 } })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: unknown) => pageerrors.push(String(error).slice(0, 500)))
    await page.emulateMedia({ colorScheme: "light" })
    await page.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 60000 })

    // The consent card waits, and the page holds no books session: the sign-in card.
    const form = page.locator('form[aria-label="Sign in to books"]')
    await form.waitFor({ timeout: 90000 })
    await measure(page, "sign-in", ["Sign in to books", "One-time code"])
    await form.locator('input[name="name"]').fill(person)
    await form.locator('input[name="code"]').fill(code)
    await measure(page, "sign-in filled", ["Sign in to books"])
    await form.locator('button[type="submit"]').click()
    await form.waitFor({ state: "detached", timeout: 30000 })

    // The consent card before Yes, in the chat.
    await page.locator(CARD).locator('[data-slot="books-card-yes"]').first().waitFor({ timeout: 60000 })
    await measure(page, "consent card", ["Yes"])

    // The waiting page with the consent card, before and after Yes. A card
    // answered there stays drawn; in the chat it leaves as the turn goes on.
    await page.goto(inboxUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
    const consent = page.locator(`[data-component="erpclaw-books-inbox"] ${CARD}`).first()
    await consent.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 60000 })
    await measure(page, "waiting page", ["Waiting for your OK", "Done today", "Nothing decided yet."])
    await consent.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
    await consent.locator('[data-slot="books-card-state"]', { hasText: "You said yes" }).waitFor({ timeout: 30000 })
    await measure(page, "consent card after yes", ["You said yes"])

    // The answer card with its Details open, and the invoice card before Yes, in the chat.
    await page.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
    const details = page.locator('[data-slot="books-details"]').first()
    await details.waitFor({ timeout: 90000 })
    await details.locator("summary").click({ timeout: 10000 })
    await page.locator(CARD).locator('[data-slot="books-card-yes"]').first().waitFor({ timeout: 90000 })
    await measure(page, "answer card and invoice card", ["Details", "What ERPClaw returned", "Yes"])

    // The waiting page: the invoice card before and after Yes, the consent done today.
    await page.goto(inboxUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
    const invoice = page.locator(`[data-component="erpclaw-books-inbox"] ${CARD}`).first()
    await invoice.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 60000 })
    await page.locator('[data-slot="books-inbox-done-line"]').first().waitFor({ timeout: 30000 })
    await measure(page, "waiting page with done today", ["Waiting for your OK", "Done today"])
    await invoice.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
    await invoice.locator('[data-slot="books-card-state"]', { hasText: "You said yes" }).waitFor({ timeout: 30000 })
    await invoice.locator('[data-slot="books-card-number"]').waitFor({ timeout: 30000 })
    await measure(page, "invoice card after yes", ["You said yes", "New ledger rows"])

    // The photo: a HEIC photo gets its words; a JPEG gets the question, and Keep its line.
    await page.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
    const editor = page.locator('[data-component="composer-editor"]').first()
    await editor.waitFor({ timeout: 60000 })
    await page.locator('[data-component="erpclaw-books-chip"]').first().waitFor({ timeout: 30000 })
    await page.waitForFunction(() => !document.querySelector('[data-component="erpclaw-books-card"] [data-slot="books-card-yes"]'), null, { timeout: 60000 })
    await page.evaluate(async () => {
      const drop = (file: File) => {
        const data = new DataTransfer()
        data.items.add(file)
        document.dispatchEvent(new DragEvent("drop", { dataTransfer: data, bubbles: true, cancelable: true }))
      }
      drop(new File([new Uint8Array([0, 0, 0, 24, 102, 116, 121, 112, 104, 101, 105, 99])], "receipt.heic", { type: "image/heic" }))
    })
    await page.locator('[data-component="erpclaw-photo-notice"]').first().waitFor({ timeout: 30000 })
    await measure(page, "photo notice", ["HEIC"])
    await page.evaluate(() => document.querySelectorAll('[data-component="erpclaw-photo-notice"]').forEach((node) => node.remove()))
    await page.evaluate(async () => {
      const canvas = document.createElement("canvas")
      canvas.width = 32
      canvas.height = 24
      const ctx = canvas.getContext("2d")!
      ctx.fillStyle = "#c08040"
      ctx.fillRect(0, 0, 32, 24)
      const blob: Blob = await new Promise((done) => canvas.toBlob((b) => done(b!), "image/jpeg", 0.9))
      const data = new DataTransfer()
      data.items.add(new File([blob], "receipt.jpg", { type: "image/jpeg" }))
      document.dispatchEvent(new DragEvent("drop", { dataTransfer: data, bubbles: true, cancelable: true }))
    })
    await page.waitForTimeout(1500)
    await editor.click()
    await page.keyboard.type("A receipt for lunch.")
    await page.keyboard.press("Enter")
    const question = page.locator('[data-component="erpclaw-photo-question"]')
    await question.waitFor({ timeout: 30000 })
    await measure(page, "photo question", ["Send the photo"])
    await question.locator('[data-slot="erpclaw-photo-keep"]').click({ timeout: 10000 })
    await page.locator('[data-component="erpclaw-photo-notice"]').first().waitFor({ timeout: 30000 })
    await measure(page, "photo kept", ["The photo stays"])

    console.log("THEME-RESULT " + JSON.stringify({ ok: true, pageerrors, results }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("THEME-RESULT " + JSON.stringify({ ok: false, results, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


FILES = [
    "packages/app/src/session/erpclaw-books-panel.tsx",
    "packages/app/src/session/requests/books-card-panel.tsx",
    "packages/app/src/session/requests/books-inbox-route.tsx",
    "packages/app/src/session/requests/books-sign-in.ts",
    "packages/session-ui/src/tools/erpclaw-books-results-view.tsx",
]


def test_the_patch_changes_colours_of_our_parts_only_and_the_readme_names_it():
    text = PATCH.read_text(encoding="utf-8")
    files = [line.split(" b/", 1)[1] for line in text.splitlines() if line.startswith("diff --git ")]
    assert files == FILES, files
    changed = [line[1:] for line in text.splitlines()
               if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    for line in changed:
        code = line.strip()
        assert code == "" or code.startswith("//") or "color" in code or "style={{" in code \
            or code.startswith("{/*"), line
    line = next(one for one in PATCHES_README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("one theme", "Only colours change"):
        assert words in line, words


class _FileBooks:
    """Made-up books in one SQLite file, without the test or demo mark, so the chat's first request asks for a
    consent card. Seeded with the mark (a fixed date needs it), which then goes."""

    def __init__(self, folder: Path):
        self.path = folder / "theme_books_test.db"
        self.url = "sqlite:///" + str(self.path)
        self.engine = None
        self.token = ""

    def setup(self) -> str:
        from sqlalchemy import delete

        from erpclaw_core import administration, db, door, setup
        from erpclaw_core.db import EVAL_MARK, make_engine, mark_demo

        self.path.touch()
        self.engine = make_engine(self.url)
        setup.create_own_books(self.engine)
        mark_demo(self.engine, EVAL_MARK)
        old_today = os.environ.get("ERPCLAW_TODAY")
        os.environ["ERPCLAW_TODAY"] = SEED_TODAY
        try:
            owner = door.person(self.engine, "owner")
            for action, fields in SEED_STEPS:
                card = door.act(self.engine, action, dict(fields), owner, None)
                assert isinstance(card, dict) and card.get("kind") == "card", f"seed {action}: {card!r}"
                posted = door.approve(self.engine, card["card_id"], card["digest"], owner)
                assert isinstance(posted, dict) and posted.get("kind") == "posted", f"seed {action}: {posted!r}"
        finally:
            if old_today is None:
                os.environ.pop("ERPCLAW_TODAY", None)
            else:
                os.environ["ERPCLAW_TODAY"] = old_today
        with self.engine.begin() as conn:
            conn.execute(delete(db.owner).where(db.owner.c.mark.in_([db.DEMO_MARK, db.EVAL_MARK])))
            self.token = administration.issue_token(conn, "owner")
        assert self.token.strip()
        return self.url

    def code(self, name: str) -> str:
        from erpclaw_core import administration

        with self.engine.begin() as conn:
            return administration.mint_sign_in_code(conn, name, "owner")

    def close(self) -> None:
        if self.engine is not None:
            self.engine.dispose()
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.path) + suffix).unlink(missing_ok=True)


def _run_browser(work: Path, env_extra: dict) -> dict:
    script = work / "theme.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env.update(env_extra)
    env["THEME_EXE"] = _chromium_exe()
    r = subprocess.run([_resolve_bun(), "theme.ts"], cwd=work, capture_output=True, text=True, timeout=540, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("THEME-RESULT "):] for line in out.splitlines() if line.startswith("THEME-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check stopped: {data.get('error')}\nmeasured so far: " \
                           f"{json.dumps(_low(data.get('results') or []))[:3000]}"
    return data


def _low(results: list) -> list[dict]:
    return [{"stage": one["stage"], "theme": one["scheme"], **text}
            for one in results for text in one["texts"] if text["ratio"] < LEAST]


def test_live_each_text_of_our_parts_can_be_read_in_both_themes(tmp_path):
    from tests.support import chatcheck, chatdrive

    chat_path = _resolve_chat_binary()
    work = _browser_dir(tmp_path)
    books = _FileBooks(tmp_path)
    server = mock = chat = None
    try:
        url = books.setup()
        state_dir = tmp_path / "books-state"
        state_dir.mkdir()
        env = dict(os.environ)
        env["ERPCLAW_DATABASE_URL"] = url
        env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
        env["ERPCLAW_MAIL_DIR"] = str(tmp_path)
        env["TZ"] = "UTC"
        for name in ("ERPCLAW_TODAY", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_TOKEN",
                     "ERPCLAW_ALLOW_OWNER_RUNTIME", "ERPCLAW_MIGRATION_URL"):
            env.pop(name, None)
        server, _drain, public_url = chatcheck.start_books_server(env)
        mock, mock_url = mock_model_mod.start(list(SCRIPT))
        os.environ["ERPCLAW_BOOKS_URL"] = public_url
        chat = chatdrive.Chat(
            chat_path=chat_path, books_url=public_url, books_token=books.token, books_today=LIVE_TODAY,
            trial_dir=str(tmp_path / "trial"),
            settings=S.render(books_url=public_url, model="mock/mock-small", mock_url=mock_url), keep_keys=())
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        chat.prompt(sid, "How much do our customers owe us, and then invoice Acme Corporation for 2 Copper Wire.")
        assert chatcheck.wait_for_form(chat, set(), 120), "the chat showed no consent card"

        seen = _run_browser(work, {"THEME_SESSION_URL": _session_url(chat, sid), "THEME_INBOX_URL": _inbox_url(chat),
                                   "THEME_NAME": "owner", "THEME_CODE": books.code("owner")})
    finally:
        os.environ.pop("ERPCLAW_BOOKS_URL", None)
        if chat is not None:
            try:
                chat.stop()
            except Exception:
                pass
        if mock is not None:
            mock.shutdown()
            mock.server_close()
        if server is not None:
            chatcheck.stop_process(server)
        books.close()

    results = seen["results"]
    (tmp_path / "theme-results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    stages = {one["stage"] for one in results}
    assert len(results) == 2 * len(stages) and len(stages) == 11, sorted(stages)
    for one in results:
        assert one["texts"], f"no text of our parts at {one['stage']} ({one['scheme']})"
        assert not one["missing"], f"at {one['stage']} ({one['scheme']}) the page did not show {one['missing']}"
    parts = {text["part"] for one in results for text in one["texts"]}
    for part in ("erpclaw-books-chip", "erpclaw-inbox-link", "erpclaw-books-card", "erpclaw-books-result",
                 "erpclaw-books-inbox", "Sign in to books", "erpclaw-photo-question", "erpclaw-photo-notice"):
        assert part in parts, f"the page never showed {part}: {sorted(parts)}"
    assert _low(results) == [], json.dumps(_low(results), indent=1)[:6000]
    assert seen["pageerrors"] == [], seen["pageerrors"]
