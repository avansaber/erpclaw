"""A Yes on the card page that gets no usable answer checks the result first.

The page's Yes may have reached the books server even when its answer
does not come back usable. So a failed Yes shows "Checking the result.
Do not answer again.", reads the card JSON again, and only then draws
the outcome: a reload when the card left ``waits``, and "Not saved. Try
again." only when the card still waits. A failed No or Change keeps the
not-saved line at once, with no second read. The Yes is never sent again
by the script.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from erpclaw_books_server.views import card_page

CHECKING_LINE = "Checking the result. Do not answer again."
NOT_SAVED_LINE = "Not saved. Try again."


def _page() -> str:
    card = {
        "state": "waits",
        "action": "create_invoice",
        "title": "Create and submit a sales invoice",
        "rows": [{"label": "Company", "value": "Stark Manufacturing", "amounts": []}],
        "books": [],
        "warnings": [],
        "filled_in": [],
        "prepared_by": "owner",
        "prepared_at": "2026-11-15T10:42:07Z",
        "approvable": True,
        "replaces": False,
        "expires_in_sec": 571,
        "version": 3,
    }
    return card_page(card, "csrfone", "owner")


def _script(page: str) -> str:
    found = re.search(r"<script>(.*?)</script>", page, re.S)
    assert found, "the card page holds no script"
    return found.group(1)


def _resolve_bun() -> str:
    cand = Path.home() / ".bun" / "bin" / "bun"
    if cand.is_file():
        return str(cand)
    found = shutil.which("bun")
    if found:
        return found
    pytest.skip("bun is missing: the card page script check needs it")


# A small stand-in page: elements for every id the script reads, a fetch
# that plays the scenario, and a reload counter. It runs the exact script
# text the page serves.
HARNESS = r"""
import { readFileSync } from "node:fs"

const code = readFileSync(process.env.SCRIPT_FILE ?? "", "utf8")
const scenario = JSON.parse(process.env.SCENARIO ?? "{}")

function el(id, value) {
  return {
    id,
    value: value ?? "",
    hidden: id === "change-box" || id === "oops" || id === "expired",
    textContent: "",
    disabled: false,
    getAttribute() { return null },
  }
}

const els = {
  csrf: el("csrf", "csrfone"),
  version: el("version", "3"),
  oops: el("oops"),
  yes: el("yes"),
  no: el("no"),
  "change-open": el("change-open"),
  "change-box": el("change-box"),
  "change-send": el("change-send"),
  note: el("note", "make it 3"),
  foot: el("foot"),
  expired: el("expired"),
}
let reloads = 0
const calls: string[] = []

globalThis.window = { location: { pathname: "/a/cardone" } }
globalThis.location = { reload() { reloads += 1 } }
globalThis.document = {
  getElementById(id) { return els[id] ?? null },
  querySelectorAll() { return [els["no"], els["change-open"], els.yes] },
}
globalThis.setInterval = () => 0
globalThis.fetch = async (url, init = {}) => {
  const method = init.method ?? "GET"
  calls.push(`${method} ${url}`)
  if (method === "POST") {
    if (scenario.post === "throw") throw new Error("lost")
    return { ok: false, status: scenario.postStatus ?? 502, json: async () => ({ error: "bad gateway" }) }
  }
  return { ok: true, status: 200, json: async () => ({ state: scenario.getState }) }
}

;(0, eval)(code)

const tick = () => new Promise((resolve) => setTimeout(resolve, 0))
async function settles() {
  for (let i = 0; i < 40; i++) await tick()
}

if (scenario.click === "yes") els.yes.onclick()
else if (scenario.click === "no") els.no.onclick()
else if (scenario.click === "change") els["change-send"].onclick()
await settles()

console.log("RESULT " + JSON.stringify({
  calls,
  reloads,
  oops: els.oops.textContent,
  oopsHidden: els.oops.hidden,
  yesDisabled: els.yes.disabled,
}))
"""


def _run_script(tmp_path: Path, page: str, scenario: dict) -> dict:
    bun = _resolve_bun()
    script_file = tmp_path / "card-script.js"
    script_file.write_text(_script(page), encoding="utf-8")
    harness = tmp_path / "card-harness.ts"
    harness.write_text(HARNESS, encoding="utf-8")
    env = dict(os.environ)
    env["SCRIPT_FILE"] = str(script_file)
    env["SCENARIO"] = json.dumps(scenario)
    r = subprocess.run([bun, str(harness)], capture_output=True, text=True,
                       timeout=120, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("RESULT "):] for line in out.splitlines()
             if line.startswith("RESULT ")]
    assert found, f"the harness printed no result (exit {r.returncode}):\n{out[-2000:]}"
    return json.loads(found[-1])


def test_card_page_yes_retries_the_read_before_not_saved(tmp_path):
    page = _page()
    script = _script(page)
    # The checking line exists, and the script reads the card JSON again
    # (a GET of the card path with no answer suffix) before it can show
    # the not-saved line for a Yes.
    assert CHECKING_LINE in script
    assert '"/api/cards/" + tok, {' in script or '"/api/cards/" + tok,' in script \
        or 'fetch("/api/cards/" + tok,' in script or 'fetch("/api/cards/" + tok, {' in script, script

    # The Yes answer never arrives, the card on re-read has posted: the
    # script asked once by POST, asked again by GET, and reloaded.
    seen = _run_script(tmp_path, page, {"click": "yes", "post": "throw", "getState": "posted"})
    assert seen["calls"] == ["POST /api/cards/cardone/yes", "GET /api/cards/cardone"], seen
    assert seen["reloads"] == 1, seen
    assert seen["oops"] == CHECKING_LINE, seen
    assert seen["oopsHidden"] is False, seen

    # The Yes answers 502 and the re-read still waits: only now does the
    # not-saved line show, and the buttons come back. No second Yes.
    seen = _run_script(tmp_path, page, {"click": "yes", "postStatus": 502, "getState": "waits"})
    assert seen["calls"] == ["POST /api/cards/cardone/yes", "GET /api/cards/cardone"], seen
    assert seen["reloads"] == 0, seen
    assert seen["oops"] == NOT_SAVED_LINE, seen
    assert seen["yesDisabled"] is False, seen


def test_card_page_no_and_change_keep_todays_text(tmp_path):
    page = _page()
    # No answers 502: the not-saved line at once, and no second read.
    seen = _run_script(tmp_path, page, {"click": "no", "postStatus": 502, "getState": "posted"})
    assert seen["calls"] == ["POST /api/cards/cardone/no"], seen
    assert seen["reloads"] == 0, seen
    assert seen["oops"] == NOT_SAVED_LINE, seen

    # Change answers 502: the same, at once.
    seen = _run_script(tmp_path, page, {"click": "change", "postStatus": 502, "getState": "posted"})
    assert seen["calls"] == ["POST /api/cards/cardone/change"], seen
    assert seen["reloads"] == 0, seen
    assert seen["oops"] == NOT_SAVED_LINE, seen
