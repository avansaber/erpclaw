"""The read card's Details fold,
and a loaded result folds into it, in patch 18.

Patch 18 (``18-erpclaw-books-list-rows.patch``, the read-card patch) also:

- keeps the read card's Details fold (``DetailsFold``, patch 11) folded and
   draws it only when the technical block holds something that the rows
   above do not show: another key of ``data``, rows that are no list or a
   row that is no record, an amount that is no record or holds another key,
   a currency that is no text, or a ``source``. By the JSON's keys only,
   never by its words (rule 6);
- draws a books result of kind ``loaded`` (the loader's answer) as its card's Details part only,
   folded: no title, no text, no row of its own.

Patch 18's own items change no other patch. The read card's files are
pinned to patches 11 and 18 in ``test_list_rows.py``, and to those two
and the figures-once patch here: that patch draws each figure once and
leaves the fold's rule as it is. The bun suite of these items,
``details_fold.test.ts`` beside this file, is copied into a patched
copy of the pinned source when it runs, and is no part of a patch.

The live check needs ``ERPCLAW_CHAT_PATH`` (the built program), the
stand-in model and made-up books, with the books server's loader on.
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

from _opencode_tree import make_tree, remove_tree  # noqa: E402
from test_books_card import (  # noqa: E402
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
PATCH_11 = "11-erpclaw-books-results.patch"

TOOLS = "packages/session-ui/src/tools"
RESULTS_TS = f"{TOOLS}/erpclaw-books-results.ts"
RESULTS_VIEW = f"{TOOLS}/erpclaw-books-results-view.tsx"
LIST_TEST = f"{TOOLS}/erpclaw-books-list-rows.test.ts"
LIST_PRELOAD = f"{TOOLS}/erpclaw-books-list-rows-preload.ts"

BUN_SUITE = Path(__file__).resolve().parent / "details_fold.test.ts"
BUN_SUITE_NAME = "erpclaw-details-fold.test.ts"
EXPECTED_BUN_PASS = 5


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


def _added(patch: Path) -> str:
    """Every added line of a patch."""
    return "\n".join(line[1:] for line in patch.read_text(encoding="utf-8").splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_items_6_and_8_are_in_patch_18_and_no_other_patch():
    """Patch 18 holds both items with its own four files; no other patch
    draws the fold or the loader's answer, and the read card's files stay
    with patches 11 and 18 (test_list_rows's pin), the figures-once patch and
    the one-theme patch, which changes the card's colours only."""
    assert sorted(_patch_files(PATCH)) == sorted([RESULTS_TS, RESULTS_VIEW, LIST_TEST, LIST_PRELOAD])
    added = _added(PATCH)
    for mark in ("detailsMore: boolean", "detailsMore: detailsHoldMore(",
                 'if (parsed.kind === "loaded")', "<Show when={view().detailsMore}>",
                 'onlyKind(view(), "loaded")'):
        assert mark in added, mark
    for other in sorted(PATCHES.glob("*.patch")):
        if other == PATCH:
            continue
        text = _added(other)
        assert "detailsMore" not in text and "detailsHoldMore" not in text, other.name
        assert '"loaded"' not in text, other.name
        assert BUN_SUITE_NAME not in other.read_text(encoding="utf-8"), other.name
    touching = sorted(p.name for p in PATCHES.glob("*.patch")
                      if {RESULTS_TS, RESULTS_VIEW} & set(_patch_files(p)))
    assert touching == [PATCH_11, PATCH.name, "32-erpclaw-books-figures-once.patch",
                        "49-erpclaw-one-theme.patch"], touching
    assert BUN_SUITE.is_file(), BUN_SUITE


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-fold-patched") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def _function_body(source: str, signature: str) -> str:
    found = re.search(re.escape(signature) + r"[^\n]*\{\n(.*?)\n\}\n", source, re.S)
    assert found, f"no {signature} in the module"
    return found.group(1)


def test_the_fold_is_decided_by_the_json_keys_only(patched_tree):
    """Rule 6: whether the fold shows comes from the JSON's keys and value
    types, never from the text of the books or of the model."""
    logic = (patched_tree / RESULTS_TS).read_text(encoding="utf-8")
    view = (patched_tree / RESULTS_VIEW).read_text(encoding="utf-8")
    assert 'row.key === "plugin" ? "App" : row.key' in view
    assert "const fields = fieldsOf(data)" in _function_body(logic, "function postedView(")
    body = _function_body(logic, "function detailsHoldMore(")
    assert "Object.keys(" in body
    for word in ("text", "RegExp", ".match(", ".test(", "toLowerCase", "split("):
        assert word not in body, word
    assert 'const AMOUNT_KEYS = ["what", "of", "value", "currency"]' in logic
    # The technical block stays what it was (patch 11): data, amounts, source.
    assert "details: JSON.stringify({ data, amounts, source: parsed.source ?? null }, null, 2)," in logic
    # The loader's answer is its own kind; every other unknown kind stays raw.
    assert ('if (parsed.kind === "loaded") return { kind: "loaded", details: '
            'JSON.stringify(parsed, null, 2) }') in logic


def test_the_card_draws_the_fold_folded_and_only_when_it_holds_more(patched_tree):
    view = (patched_tree / RESULTS_VIEW).read_text(encoding="utf-8")
    read_card = _function_body(view, "function ReadCard(")
    # The read card's one Details fold sits inside the Show of detailsMore.
    assert read_card.count("<DetailsFold ") == 1, read_card
    assert re.search(r"<Show when=\{view\(\)\.detailsMore\}>\s*<DetailsFold details=\{view\(\)\.details\} />\s*</Show>",
                     read_card), read_card
    # The loader's answer: its card is the Details fold only.
    assert re.search(
        r'<Match when=\{onlyKind\(view\(\), "loaded"\)\}>\s*\{\(found\) => \(\s*'
        r'<div data-component="erpclaw-books-result" data-kind="loaded">\s*'
        r"<DetailsFold details=\{found\(\)\.details\} />\s*</div>\s*\)\}\s*</Match>", view), view
    # Folded: the fold never opens itself.
    fold = _function_body(view, "function DetailsFold(")
    assert '<details data-slot="books-details" style=' in fold
    assert " open" not in fold.replace("<details data-slot", "")
    assert "innerHTML" not in view


def _link_modules(patched_tree: Path, src: Path) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def test_bun_details_fold_and_loaded_result(patched_tree):
    """The bun suite beside the read card's module.

    The fold holds more only for what the rows above do not show; a read
    whose rows show everything draws no Details fold (a long list keeps its
    own "Show details" fold); a read that holds more draws it, closed; a
    stand-in ``loaded`` answer is its own kind and draws only its folded
    Details part, no row of its own. Each draw renders the card with
    Solid's client build, so none may skip.
    """
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    shutil.copyfile(BUN_SUITE, patched_tree / TOOLS / BUN_SUITE_NAME)
    r = subprocess.run(
        [bun, "test", "--conditions=browser",
         "--preload", "./erpclaw-books-list-rows-preload.ts",
         f"./{BUN_SUITE_NAME}"],
        cwd=patched_tree / TOOLS, capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"bun test failed:\n{out}"
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out
    assert " skip" not in out, out


# ---------------------------------------------------------------------------
# Live: the built web app, the books server's loader on
# ---------------------------------------------------------------------------

READS = {"books_get_metric": "Get metric", "books_list_plugins": "List apps"}
LOAD_AREA = "invoices"

BROWSER_SCRIPT = r"""
// Live check: the served web app draws a read card's Details fold
// only when it holds more than the rows, folded, and the loader's answer as
// its folded Details part only. Reads env (FOLD_URL, FOLD_EXE,
// FOLD_EXPECT) and prints one line "FOLD-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.FOLD_URL ?? ""
const exe = process.env.FOLD_EXE ?? ""
const expected = JSON.parse(process.env.FOLD_EXPECT ?? "{}") as { reads: string[]; loadedText: string }

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    await page.locator('[data-component="erpclaw-books-result"]').first().waitFor({ timeout: 90000 })
    // Older turns page out of the DOM: sweep from the bottom to the top
    // until each card was seen.
    const reads: Record<string, unknown> = {}
    let loaded: unknown = null
    let loadedTextShown = false
    await page.mouse.move(700, 400)
    for (let sweep = 0; sweep < 25; sweep++) {
      const seen = await page.evaluate((want: { reads: string[]; loadedText: string }) => {
        const folds = (node: Element) =>
          Array.from(node.querySelectorAll("details")).map((d) => ({ slot: d.getAttribute("data-slot"), open: d.open }))
        return {
          reads: Array.from(document.querySelectorAll('[data-component="erpclaw-books-result"][data-kind="read"]')).flatMap(
            (node) => {
              const title = (node.querySelector('[data-slot="books-result-title"]') as HTMLElement | null)?.innerText ?? ""
              if (!want.reads.includes(title)) return []
              return [{
                title,
                details: folds(node),
                tables: node.querySelectorAll('[data-slot="books-table"]').length,
                text: ((node as HTMLElement).innerText ?? "").slice(0, 3000),
              }]
            },
          ),
          loaded: Array.from(document.querySelectorAll('[data-component="erpclaw-books-result"][data-kind="loaded"]')).map(
            (node) => ({
              children: Array.from(node.children).map((child) => child.tagName.toLowerCase()),
              details: folds(node),
              summaries: Array.from(node.querySelectorAll("summary")).map((s) => s.textContent ?? ""),
              shown: ((node as HTMLElement).innerText ?? "").trim(),
              rowShown: ((node.parentElement as HTMLElement | null)?.innerText ?? "").trim(),
              body: node.querySelector('[data-slot="books-details-body"]')?.textContent ?? "",
              slots: Array.from(node.querySelectorAll("[data-slot]")).map((el) => el.getAttribute("data-slot")),
            }),
          ),
          loadedTextShown: want.loadedText !== "" && (document.body.innerText ?? "").includes(want.loadedText),
        }
      }, expected)
      for (const card of seen.reads) if (!(card.title in reads)) reads[card.title] = card
      if (loaded === null && seen.loaded.length > 0) loaded = seen.loaded
      loadedTextShown = loadedTextShown || seen.loadedTextShown
      if (Object.keys(reads).length >= expected.reads.length && loaded !== null) break
      await page.mouse.wheel(0, -1500)
      await page.waitForTimeout(800)
    }
    console.log("FOLD-RESULT " + JSON.stringify({ ok: true, pageerrors, reads, loaded, loadedTextShown }))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("FOLD-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 2000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live-fold.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["FOLD_URL"] = url
    env["FOLD_EXE"] = _chromium_exe()
    env["FOLD_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live-fold.ts"], cwd=work, capture_output=True,
                       text=True, timeout=300, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("FOLD-RESULT "):] for line in out.splitlines()
             if line.startswith("FOLD-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_the_fold_shows_only_when_it_holds_more_and_a_loaded_answer_folds_into_it(
        tmp_path, monkeypatch):
    """On made-up books with the loader on, the stand-in model (no words)
    reads receivables, lists the plugins and loads an area. The browser
    shows the receivables card's Details fold, closed (its data holds the
    figure, which no row shows); the plugins card, whose rows show all its
    data, has no Details fold; the loader's answer is only a folded Details
    part: no title, no text, no row, and its sentence is not on the page."""
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "fold", [
            {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
            {"text": ""},
            {"call": {"name": "books_list_plugins", "arguments": {}}},
            {"text": ""},
            {"call": {"name": "books_load_tools", "arguments": {"area": LOAD_AREA}}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "How much do our customers owe us?")
        assert chat.wait_idle(sid, 120), "the metric turn did not end"
        chat.prompt(sid, "Which plugins are there?")
        assert chat.wait_idle(sid, 120), "the plugins turn did not end"
        chat.prompt(sid, "I want to send an invoice.")
        assert chat.wait_idle(sid, 120), "the load turn did not end"

        raw = chat.raw_messages(sid)
        results = {part["name"]: json.loads(part["text"]) for part in _tool_parts(raw)}
        assert set(results) == {*READS, "books_load_tools"}, sorted(results)
        metric, plugins = results["books_get_metric"], results["books_list_plugins"]
        loaded = results["books_load_tools"]
        # The receivables figure is a key of data that no row shows.
        assert metric["kind"] == "read" and set(metric["data"]) - {"rows"}, metric
        # The plugins' rows show all of its data: records only, no amount, no source.
        assert plugins["kind"] == "read" and set(plugins["data"]) == {"rows"}, plugins
        assert plugins["data"]["rows"] and all(isinstance(row, dict) for row in plugins["data"]["rows"]), plugins
        assert plugins["amounts"] == [] and plugins.get("source") is None, plugins
        # The books server's own loader answer.
        assert loaded["kind"] == "loaded" and loaded["area"] == LOAD_AREA, loaded
        assert loaded["text"].startswith("Ready: "), loaded

        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            {"reads": list(READS.values()), "loadedText": loaded["text"]})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert set(seen["reads"]) == set(READS.values()), seen["reads"]
        # Closed when it holds more; absent when the rows show all.
        metric_card = seen["reads"]["Get metric"]
        assert metric_card["details"] == [{"slot": "books-details", "open": False}], metric_card
        plugins_card = seen["reads"]["List apps"]
        assert plugins_card["tables"] >= 1, plugins_card
        # Only a long list's own fold ("Show details"), no Details fold.
        assert [fold["slot"] for fold in plugins_card["details"]] in ([], ["books-list-more"]), plugins_card
        for fold in plugins_card["details"]:
            assert fold["open"] is False, plugins_card
        # The loader's answer is its folded Details part only.
        assert seen["loaded"] is not None and len(seen["loaded"]) == 1, seen["loaded"]
        part = seen["loaded"][0]
        assert part["children"] == ["details"], part
        assert part["details"] == [{"slot": "books-details", "open": False}], part
        assert part["summaries"] == ["Details"], part
        assert part["shown"] == "Details", part
        assert part["rowShown"] == "Details", part
        assert set(part["slots"]) == {"books-details", "books-details-body"}, part
        assert json.loads(part["body"]) == loaded, part
        assert seen["loadedTextShown"] is False, seen
    finally:
        _stop_world(books, chat, mock_server, server_proc)
