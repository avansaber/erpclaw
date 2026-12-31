"""Nothing of ours lies over the buttons of a books card.

Two of our parts stood over a card's No, Change something and Yes. The photo notice ("The photo stays on this
computer. ...") stood 96 pixels above the bottom of the window, where the card and its buttons stand above the
composer, for its 12 seconds. The help card "How ERPClaw works" stands at the top right of the window, and on the page
"Waiting for your OK", a list of cards from the top, it lay over the end of "Yes, go ahead". Patch 55 puts the photo
notice at the top of the window, below the title bar, and keeps the help card away while that page shows a card with
its buttons; it shows again when no card there waits. In a conversation the help card stays as it is: the card stands
at the bottom there, far below it.

The live case drives the chat page in Chromium at a width of 1280 and of 390, in the light and in the dark theme,
through the built chat program, the scripted model and made-up books in one SQLite file. At each button of a card it
asks the page which element is on top at fifteen points of the button, and none may be the help card or the photo
notice. It needs ``ERPCLAW_CHAT_PATH`` (the built program), Chromium and the pinned source with its packages installed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_books_card import _chromium_exe, _resolve_bun, _session_url  # noqa: E402
from test_books_inbox import _inbox_url  # noqa: E402
from test_card_own_conversation import _World  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "55-erpclaw-card-buttons-clear.patch"
README = PATCHES / "README.md"
PHOTO = "packages/app/src/composer/erpclaw-receipt-photo.ts"
CHIP = "packages/app/src/shell/titlebar/erpclaw-books-chip.tsx"

CUSTOMER = "Larkspur Joinery"
EXPENSE = {"amount": "45.00", "account": "Office Supplies"}


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def test_the_patch_changes_the_place_of_the_notice_and_when_the_help_card_shows_and_the_readme_names_it():
    assert _patch_files(PATCH) == [PHOTO, CHIP]
    text = PATCH.read_text(encoding="utf-8")
    removed = [line[1:] for line in text.splitlines() if line.startswith("-") and not line.startswith("---")]
    added = [line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++")]
    # The notice keeps its words, its look and its 12 seconds: only its place changes.
    assert any("bottom:96px" in line for line in removed) and any("top:56px" in line for line in added)
    assert not [line for line in removed if "NOTICE_MS" in line or "textContent" in line]
    # The help card keeps its words, its place and its look.
    assert not [line for line in removed if "ERPCLAW_HELP" in line or "class=" in line]
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("top of the window", "Waiting for your OK", "shows again"):
        assert words in line, words


BROWSER_SCRIPT = r"""
// Reads env CLEAR_EXE, CLEAR_FIRST (the conversation with a card), CLEAR_SECOND (a conversation for the photo),
// CLEAR_INBOX, CLEAR_NAME, CLEAR_CODE; prints "CLEAR-RESULT {...}".
import { chromium } from "@playwright/test"

const CARD = '[data-component="erpclaw-books-card"]'
const BUTTONS = ['books-card-no', 'books-card-change-open', 'books-card-yes']
const HELP = '[data-component="erpclaw-help-card"]'
const NOTICE = '[data-component="erpclaw-photo-notice"]'
const SIZES = [{ width: 1280, height: 900 }, { width: 390, height: 844 }]
const checks: Record<string, unknown>[] = []

// In the page: for each visible button of a card, the points of a grid over it (five across, three down, the outer
// ones close to its edges) where the help card or the photo notice is on top.
function coveredIn(args: { card: string; slots: string[]; ours: string }) {
  const out: { slot: string; text: string; points: number; covered: string[] }[] = []
  for (const slot of args.slots) {
    for (const button of Array.from(document.querySelectorAll(`${args.card} [data-slot="${slot}"]`)) as HTMLElement[]) {
      const r = button.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) continue
      const covered: string[] = []
      let points = 0
      for (const across of [0.02, 0.25, 0.5, 0.75, 0.98])
        for (const down of [0.1, 0.5, 0.9]) {
          const x = r.left + r.width * across
          const y = r.top + r.height * down
          if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue
          points += 1
          const top = document.elementFromPoint(x, y)
          const ours = top?.closest(args.ours)
          if (ours) covered.push(`${across},${down}: ${ours.getAttribute("data-component")}`)
        }
      out.push({ slot, text: (button.innerText ?? "").trim(), points, covered, box: [r.left, r.top, r.right, r.bottom].map(Math.round) })
    }
  }
  return out
}

async function measure(page: any, stage: string, needs: string[]) {
  for (const size of SIZES) {
    await page.setViewportSize(size)
    for (const scheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme: scheme })
      await page.waitForTimeout(250)
      const buttons = await page.evaluate(coveredIn, { card: CARD, slots: BUTTONS, ours: `${HELP}, ${NOTICE}` })
      const shown: Record<string, number> = {}
      for (const need of needs) shown[need] = await page.locator(need).count()
      const parts = await page.evaluate((ours: string) =>
        Array.from(document.querySelectorAll(ours)).map((node) => {
          const r = node.getBoundingClientRect()
          return [node.getAttribute("data-component"), ...[r.left, r.top, r.right, r.bottom].map(Math.round)]
        }), `${HELP}, ${NOTICE}`)
      checks.push({ stage, width: size.width, scheme, buttons, shown, parts })
    }
  }
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CLEAR_EXE ?? "" })
  try {
    const context = await browser.newContext({ serviceWorkers: "block", viewport: SIZES[0] })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error: unknown) => pageerrors.push(String(error).slice(0, 500)))

    // The first sign-in of this browser, on the card of the first conversation: the help card comes.
    await page.goto(process.env.CLEAR_FIRST ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const form = page.locator('form[aria-label="Sign in to books"]')
    await form.waitFor({ timeout: 90000 })
    await form.locator('input[name="name"]').fill(process.env.CLEAR_NAME ?? "")
    await form.locator('input[name="code"]').fill(process.env.CLEAR_CODE ?? "")
    await form.locator('button[type="submit"]').click()
    await form.waitFor({ state: "detached", timeout: 30000 })
    await page.locator(`${CARD} [data-slot="books-card-yes"]`).first().waitFor({ timeout: 60000 })
    await page.locator(HELP).waitFor({ timeout: 30000 })
    await measure(page, "card in the conversation, with the help card", [HELP])

    // The page "Waiting for your OK" with that card.
    await page.setViewportSize(SIZES[0])
    await page.goto(process.env.CLEAR_INBOX ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const waiting = page.locator(`[data-component="erpclaw-books-inbox"] ${CARD}`).first()
    await waiting.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 60000 })
    await page.waitForTimeout(1000)
    await measure(page, "waiting page", [])

    // Answered there, no card waits on the page: the help card shows again.
    await page.setViewportSize(SIZES[0])
    await waiting.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
    await waiting.locator('[data-slot="books-card-state"]', { hasText: "You said yes" }).waitFor({ timeout: 30000 })
    await page.locator(HELP).waitFor({ timeout: 30000 })
    checks.push({ stage: "waiting page, nothing waits", help: await page.locator(HELP).count() })

    // A photo kept on this computer: its notice, and the expense card that follows while the notice is there.
    await page.goto(process.env.CLEAR_SECOND ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const editor = page.locator('[data-component="composer-editor"]').first()
    await editor.waitFor({ timeout: 60000 })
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
    await page.keyboard.type("A receipt for office supplies.")
    await page.keyboard.press("Enter")
    const question = page.locator('[data-component="erpclaw-photo-question"]')
    await question.waitFor({ timeout: 30000 })
    await question.locator('[data-slot="erpclaw-photo-keep"]').click({ timeout: 10000 })
    await page.locator(NOTICE).first().waitFor({ timeout: 30000 })
    await page.locator(`${CARD} [data-slot="books-card-yes"]`).first().waitFor({ timeout: 60000 })
    await measure(page, "expense card with the photo notice", [NOTICE])

    console.log("CLEAR-RESULT " + JSON.stringify({ ok: true, pageerrors, checks }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("CLEAR-RESULT " + JSON.stringify({ ok: false, checks, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def test_live_neither_the_photo_notice_nor_the_help_card_covers_the_buttons_of_a_card(tmp_path):
    world = None
    try:
        world = _World(tmp_path, [
            {"call": {"name": "books_add_customer", "arguments": {"name": CUSTOMER}}},
            {"text": "Done."},
            {"call": {"name": "books_record_expense", "arguments": dict(EXPENSE)}},
            {"text": "Done."},
        ])
        first, second = world.session("first"), world.session("second")
        world.ask(first, CUSTOMER, set())
        script = world.work / "clear.ts"
        script.write_text(BROWSER_SCRIPT, encoding="utf-8")
        env = dict(os.environ, CLEAR_EXE=_chromium_exe(), CLEAR_FIRST=_session_url(world.chat, first),
                   CLEAR_SECOND=_session_url(world.chat, second), CLEAR_INBOX=_inbox_url(world.chat),
                   CLEAR_NAME="owner", CLEAR_CODE=world.books.code())
        r = subprocess.run([_resolve_bun(), "clear.ts"], cwd=world.work, capture_output=True, text=True, timeout=500,
                           env=env)
    finally:
        if world is not None:
            world.close()
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("CLEAR-RESULT "):] for line in out.splitlines() if line.startswith("CLEAR-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    seen = json.loads(found[-1])
    (tmp_path / "clear-results.json").write_text(json.dumps(seen, indent=1), encoding="utf-8")
    assert seen.get("ok"), f"the page check stopped: {seen.get('error')}\n{json.dumps(seen.get('checks'))[:3000]}"
    assert seen["pageerrors"] == [], seen["pageerrors"]
    measured = [one for one in seen["checks"] if "buttons" in one]
    stages = {one["stage"] for one in measured}
    assert len(stages) == 3 and len(measured) == 3 * 4, sorted(stages)
    for one in measured:
        where = f"{one['stage']} at {one['width']} ({one['scheme']})"
        buttons = one["buttons"]
        # Every measure saw the three buttons of a card, each with at least one point in the window.
        assert {b["slot"] for b in buttons if b["points"]} == {"books-card-no", "books-card-change-open",
                                                               "books-card-yes"}, (where, buttons)
        assert [b for b in buttons if b["covered"]] == [], (where, buttons)
        # The part was there while the buttons were measured.
        for need, count in one["shown"].items():
            assert count >= 1, (where, need)
    assert [one for one in seen["checks"] if one["stage"] == "waiting page, nothing waits"] == [
        {"stage": "waiting page, nothing waits", "help": 1}]
