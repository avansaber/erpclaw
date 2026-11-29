"""A list read shows each row's own fields, not "— —" lines.

Patch 11's read card kept only ``name`` and ``value`` of each row of
``data.rows``, so the rows of a list read (number, date, party, amount ...)
drew as "— —" lines. Patch 18, on top of patch 17, draws such rows as a
table: one column per key that the rows hold, in the order of the books
server's JSON (never words of the model's text), each value exactly as the
engine gave it. A list of more than 10 rows shows its first 10 and folds the
rest under "Show details". Rows of ``name`` and ``value`` keep their
two-column lines. Patch 11 and every earlier patch stay as they are.

Static checks and the ``bun`` suite beside the module run on a copy of the
pinned source with every patch applied in name order. The live check needs
``ERPCLAW_CHAT_PATH`` (the built program): on made-up books with two
invoices and two expenses recorded today, the stand-in model (no words)
lists today's lines, and the browser shows each row's number, date, party
and amount from the tool result's JSON, the first 10 open and the rest under
"Show details", with no "— —" line.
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
from test_books_results import (  # noqa: E402
    LIVE_TODAY,
    _assistant_texts,
    _browser_dir,
    _chromium_exe,
    _resolve_bun,
    _session_url,
    _start_world,
    _stop_world,
    _tool_parts,
)

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "18-erpclaw-books-list-rows.patch"
PATCH_17 = "17-erpclaw-books-display.patch"
PATCHES_README = PATCHES / "README.md"

TOOLS = "packages/session-ui/src/tools"
RESULTS_TS = f"{TOOLS}/erpclaw-books-results.ts"
RESULTS_VIEW = f"{TOOLS}/erpclaw-books-results-view.tsx"
LIST_TEST = f"{TOOLS}/erpclaw-books-list-rows.test.ts"
LIST_PRELOAD = f"{TOOLS}/erpclaw-books-list-rows-preload.ts"

EXPECTED_BUN_PASS = 9
ROWS_SHOWN = 10


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def _patch_files(patch: Path) -> list[str]:
    out = []
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" ")
            assert parts[-1].startswith("b/"), line
            out.append(parts[-1][2:])
    return out


def test_patch_exists_and_changes_only_the_read_card_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    assert sorted(_patch_files(PATCH)) == sorted([RESULTS_TS, RESULTS_VIEW, LIST_TEST, LIST_PRELOAD])


def test_patch_comes_right_after_patch_17_and_the_readme_names_it():
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PATCH.name) == names.index(PATCH_17) + 1, names
    assert PATCH.name in PATCHES_README.read_text(encoding="utf-8")


def test_only_patch_11_and_patch_18_touch_the_read_card():
    """The fix is a new patch on top: no other patch changes the card's files."""
    touching = sorted(p.name for p in PATCHES.glob("*.patch")
                      if {RESULTS_TS, RESULTS_VIEW} & set(_patch_files(p)))
    assert touching == ["11-erpclaw-books-results.patch", PATCH.name], touching


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-rows-patched") / "src"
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


def test_columns_come_from_the_rows_keys_only(patched_tree):
    """Rule 6: the table's columns are the JSON rows' keys, never text."""
    logic = (patched_tree / RESULTS_TS).read_text(encoding="utf-8")
    found = re.search(r"\nfunction tableOf\(data: unknown\): BooksTable \| null \{\n(.*?)\n\}\n",
                      logic, re.S)
    assert found, "no tableOf in the results module"
    body = found.group(1)
    assert "Object.keys(row)" in body
    assert "text" not in body.replace("textOf", "")
    assert "export const BOOKS_LIST_ROWS_SHOWN = 10" in logic
    view = (patched_tree / RESULTS_VIEW).read_text(encoding="utf-8")
    assert ">Show details<" in view
    assert 'data-slot="books-table"' in view
    assert "innerHTML" not in view
    # Patch 11's marks stay.
    for mark in ("What was asked", "What ERPClaw returned", ">Details<"):
        assert mark in view, mark


def test_bun_list_rows(patched_tree):
    """The bun suite of patch 18, on the patched tree, with its draws.

    A list read with rows of several fields draws a table with those fields
    and no "— —" row; the columns are the rows' keys in the JSON's order; a
    read with ``name`` and ``value`` rows draws as before; a list longer than
    the limit shows its first rows and the rest under "Show details"; a
    money value shows exactly as given. Each draw renders the card with
    Solid's client build, so none may skip.
    """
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
    r = subprocess.run(
        [bun, "test", "--conditions=browser",
         "--preload", "./erpclaw-books-list-rows-preload.ts",
         "./erpclaw-books-list-rows.test.ts"],
        cwd=patched_tree / TOOLS, capture_output=True, text=True, timeout=240)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out
    assert " skip" not in out, out


# ---------------------------------------------------------------------------
# Live: today's lines on made-up books, drawn from the tool result's JSON
# ---------------------------------------------------------------------------

# Two invoices and two expenses, recorded today: 4 + 4 + 2 + 2 = 12 lines.
TODAY_STEPS = [
    ("create_invoice", {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": "2"}]}),
    ("create_invoice", {"customer": "Acme Corporation",
                        "items": [{"item": "Copper Wire", "quantity": "1"}]}),
    ("record_expense", {"amount": "45.00", "account": "Office Supplies",
                        "note": "Printer paper"}),
    ("record_expense", {"amount": "12.50", "account": "Office Supplies",
                        "note": "Pens"}),
]

LIST_FIELDS = {"period": {"kind": "from_to", "start": LIVE_TODAY, "end": LIVE_TODAY}}


def _seed_today(books, monkeypatch) -> None:
    from erpclaw_core import door

    monkeypatch.setenv("ERPCLAW_TODAY", LIVE_TODAY)
    engine = books.engines[0]
    owner = door.person(engine, "owner")
    for action, fields in TODAY_STEPS:
        card = door.act(engine, action, json.loads(json.dumps(fields)), owner, None)
        assert isinstance(card, dict) and card.get("kind") == "card", f"{action}: {card!r}"
        posted = door.approve(engine, card["card_id"], card["digest"], owner)
        assert isinstance(posted, dict) and posted.get("kind") == "posted", f"{action}: {posted!r}"


def _cell(value) -> str:
    """One JSON value as the card's cell shows it (patch 11's textOf)."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, separators=(",", ":"))


BROWSER_SCRIPT = r"""
// Live check: the served web app draws a list read's rows as a table
// from the tool result's JSON. Reads env (ROWS_URL, ROWS_EXE) and prints one
// line "ROWS-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.ROWS_URL ?? ""
const exe = process.env.ROWS_EXE ?? ""

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const page = await browser.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const card = page.locator('[data-component="erpclaw-books-result"][data-kind="read"]').first()
    await card.waitFor({ timeout: 90000 })
    await card.scrollIntoViewIfNeeded({ timeout: 10000 })
    try {
      await card.locator('[data-slot="books-table"]').first().waitFor({ timeout: 30000 })
    } catch {
      // No table: report what the card shows instead.
    }
    const seen = await card.evaluate((node: HTMLElement) => {
      const cells = (row: Element) => Array.from(row.querySelectorAll("th, td")).map((cell) => cell.textContent ?? "")
      const table = (root: Element | null) =>
        root === null
          ? null
          : {
              head: Array.from(root.querySelectorAll("thead tr")).map(cells),
              rows: Array.from(root.querySelectorAll("tbody tr")).map(cells),
            }
      const list = node.querySelector('[data-slot="books-list"]')
      const more = list?.querySelector('[data-slot="books-list-more"]') as HTMLDetailsElement | null
      return {
        title: node.querySelector('[data-slot="books-result-title"]')?.textContent ?? "",
        open: table(list?.querySelector(':scope > [data-slot="books-table"]') ?? null),
        more: more === null
          ? null
          : {
              tag: more.tagName.toLowerCase(),
              open: more.open,
              summary: more.querySelector("summary")?.textContent ?? "",
              table: table(more.querySelector('[data-slot="books-table"]')),
            },
        boxLines: Array.from(node.querySelectorAll('[data-slot="books-rows"] > div')).map((row) =>
          Array.from(row.querySelectorAll("span")).map((span) => span.textContent ?? ""),
        ),
        lines: (node.innerText ?? "").split("\n"),
        detailsOpen: Array.from(node.querySelectorAll("details")).map((d) => d.open),
        links: node.querySelectorAll("a").length,
      }
    })
    console.log("ROWS-RESULT " + JSON.stringify({ ok: true, pageerrors, ...seen }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("ROWS-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 2000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str) -> dict:
    bun = _resolve_bun()
    script = work / "live-rows.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["ROWS_URL"] = url
    env["ROWS_EXE"] = _chromium_exe()
    r = subprocess.run([bun, "live-rows.ts"], cwd=work, capture_output=True,
                       text=True, timeout=300, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("ROWS-RESULT "):] for line in out.splitlines()
             if line.startswith("ROWS-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_list_read_shows_each_rows_own_fields(tmp_path, monkeypatch):
    """Today's lines: each row's number, date, party and amount, no "— —" line."""
    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "rows", [
            {"call": {"name": "books_list_transactions", "arguments": LIST_FIELDS}},
            {"text": ""},
        ], monkeypatch)
    try:
        _seed_today(books, monkeypatch)
        chat.prompt(sid, "What did the books record today?")
        assert chat.wait_idle(sid, 120), "the read turn did not end"

        raw = chat.raw_messages(sid)
        parts = _tool_parts(raw)
        reads = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_list_transactions"]
        assert len(reads) == 1, parts
        read = reads[0]
        assert read["kind"] == "read", read
        rows = read["data"]["rows"]
        assert len(rows) == 12, rows
        for text in _assistant_texts(raw):
            assert text.strip() == "", f"the model said: {text!r}"
        columns = list(rows[0].keys())
        for key in ("voucher", "date", "party", "debit", "credit"):
            assert key in columns, columns
        want = [[_cell(row.get(key)) for key in columns] for row in rows]
        # The made-up books' own lines: numbers, today's date, the party, the money.
        vouchers = {row["voucher"] for row in rows}
        assert {v[:9] for v in vouchers} == {"INV-2026-", "EXP-2026-"}, vouchers
        assert {row["date"] for row in rows} == {LIVE_TODAY}, rows
        assert "Acme Corporation" in {row["party"] for row in rows}, rows
        money = {row["debit"] for row in rows} | {row["credit"] for row in rows}
        assert {"56.00", "28.00", "45.00", "12.50"} <= money, money

        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid))
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen["title"] == "List transactions", seen["title"]
        # The first 10 rows open, each with its own fields, in the JSON's order.
        assert seen["open"] is not None, f"no table; the card's lines: {seen['boxLines']}"
        assert seen["open"]["head"] == [columns], seen["open"]
        assert seen["open"]["rows"] == want[:ROWS_SHOWN], seen["open"]
        # The rest under "Show details", closed.
        more = seen["more"]
        assert more is not None, seen
        assert more["tag"] == "details" and more["open"] is False, more
        assert more["summary"] == "Show details", more
        assert more["table"]["head"] == [columns], more
        assert more["table"]["rows"] == want[ROWS_SHOWN:], more
        # Every row's number, date, party and amount shows as the JSON holds it.
        drawn = seen["open"]["rows"] + more["table"]["rows"]
        for row, cells in zip(rows, drawn):
            for key in ("voucher", "date", "party", "debit", "credit"):
                assert cells[columns.index(key)] == _cell(row[key]), (key, row, cells)
        # No "— —" line anywhere on the card.
        for parts_of_line in seen["boxLines"]:
            assert not all(part.strip() == "—" for part in parts_of_line), seen["boxLines"]
        for line in seen["lines"]:
            assert re.sub(r"\s+", "", line) != "——", seen["lines"]
        for cells in drawn:
            assert not all(cell == "—" for cell in cells), cells
        assert seen["detailsOpen"] == [False, False], seen["detailsOpen"]
        assert seen["links"] == 0, seen
    finally:
        _stop_world(books, chat, mock_server, server_proc)
