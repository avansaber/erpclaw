"""The due-work line on the view where a new conversation starts.

When the browser holds the books session's csrf cookie, the view asks
``GET /books/api/due-work`` once and shows the server's text exactly,
with one Prepare button, left out when the answer holds ``due`` false.
No line when the answer holds null, when signed out, or on any failure. Prepare posts to ``/books/api/due-work/prepare``
with the csrf header through the one books fetch layer, then the books
inbox opens, where the prepared cards wait under the person's own; the
text of each kind that was not prepared shows under the button.

Static checks and the ``bun`` suite beside ``books-due-work.ts`` run on
a copy of the pinned source with every patch applied in name order.
"""
from __future__ import annotations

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

PATCH = REPO / "chatside" / "patches" / "26-erpclaw-due-work-line.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BOOKS_DUE_WORK = "packages/app/src/session/requests/books-due-work.ts"
BOOKS_DUE_WORK_LINE = "packages/app/src/session/requests/books-due-work-line.tsx"
BOOKS_DUE_WORK_TEST = "packages/app/src/session/requests/books-due-work.test.ts"
WELCOME = "packages/app/src/new-session/erpclaw-welcome.tsx"

EXPECTED_BUN_PASS = 16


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
    pytest.skip("bun is missing: the due-work bun test needs it")


def test_patch_exists_and_stays_inside_the_due_work_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "26-erpclaw-due-work-line.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-due-work.ts", "books-due-work-line.tsx",
                 "books-due-work.test.ts", "erpclaw-welcome.tsx"):
        assert name in r.stdout, r.stdout
    # This part touches the welcome view and its own store only: no books
    # server, no engine, no CLI proxy, and none of the files the other
    # parts own (the card, inbox, sign-in and proxy parts stay as they
    # are, so their patches still apply in name order).
    for name in ("packages/cli", "packages/core", "packages/server",
                 "books-approval", "books-card.ts", "books-card.test.ts",
                 "books-sign-in", "books-inbox", "books-proxy",
                 "elicitation-controller", "routes.tsx", "layout.tsx",
                 "titlebar.tsx"):
        assert name not in r.stdout, r.stdout
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    assert len(files) == 4, files
    for name in files:
        assert ("session/requests/" in name or "new-session/" in name), name


def test_patches_readme_names_the_new_patch_in_order():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    before = text.index("24-erpclaw-no-fallback.patch")
    here = text.index(PATCH.name)
    assert before < here, "patch 26 must sit after 24"


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-due-work-clean") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    yield dst
    remove_tree(dst)


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("opencode-due-work-patched") / "src"
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    make_tree(dst, pin)
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    yield dst
    remove_tree(dst)


def test_pin_knows_no_due_work(clean_tree):
    for rel in (BOOKS_DUE_WORK, BOOKS_DUE_WORK_LINE, BOOKS_DUE_WORK_TEST):
        assert not (clean_tree / rel).exists(), rel
    view = (clean_tree / "packages/app/src/new-session/view.tsx").read_text(encoding="utf-8")
    assert "due-work" not in view.lower()
    assert "BooksDueWorkLine" not in view


def test_patched_source_holds_the_due_work_store(patched_tree):
    src = (patched_tree / BOOKS_DUE_WORK).read_text(encoding="utf-8")
    for part in ("export function booksDueWorkLine",
                 "export function booksDueWorkNotices",
                 "export function booksDueWorkDue",
                 "export function createBooksDueWork",
                 'BOOKS_DUE_WORK_PATH = "/books/api/due-work"',
                 'BOOKS_DUE_WORK_PREPARE_PATH = "/books/api/due-work/prepare"',
                 'BOOKS_DUE_WORK_INBOX_LOCATION = "/inbox"',
                 "BOOKS_DUE_WORK_PREPARE_FAILED_LINE",
                 "booksFetch", "booksCsrf",
                 "not_prepared", '"x-csrf"',
                 "application/json", "openInbox",
                 "window.location.assign"):
        assert part in src, part
    # Every books request goes through the one layer: no raw fetch() for a
    # books path in this module.
    assert src.count("fetch(") == 0, src.count("fetch(")
    # The line and the button never reach the model: no session, chat or
    # message wiring in this module.
    for part in ("useServerSDK", "useData", "sessionID", "chat/composer",
                 "books-choice", "erpclaw:books-choice"):
        assert part not in src, part
    assert (patched_tree / BOOKS_DUE_WORK_TEST).is_file()


def test_patched_line_draws_text_prepare_and_notices(patched_tree):
    line = (patched_tree / BOOKS_DUE_WORK_LINE).read_text(encoding="utf-8")
    for part in ('from "./books-due-work"', "BooksDueWorkLine",
                 "createBooksDueWork", "erpclaw-due-work-line",
                 "erpclaw-due-work-text", "erpclaw-due-work-prepare",
                 "erpclaw-due-work-notices", "erpclaw-due-work-notice",
                 "Prepare", "store.prepare()", "store.notices()",
                 "store.line()", "store.busy()", "store.due()"):
        assert part in line, part
    # The view draws outside session routes too, so it uses no server SDK.
    assert "useServerSDK" not in line
    assert "useData" not in line
    assert line.count("fetch(") == 0, line.count("fetch(")


def test_patched_welcome_shows_the_line(patched_tree):
    welcome = (patched_tree / WELCOME).read_text(encoding="utf-8")
    assert 'from "@/session/requests/books-due-work-line"' in welcome
    assert "<BooksDueWorkLine />" in welcome
    # The welcome keeps its name, company, line and examples.
    for part in ("erpclaw-welcome-name", "erpclaw-welcome-company",
                 "erpclaw-welcome-line", "erpclaw-welcome-examples",
                 "ErpclawWelcome"):
        assert part in welcome, part


def test_bun_line_null_401_failure_prepare_inbox(patched_tree):
    """The bun suite beside books-due-work.ts, on the patched tree.

    One behaviour each: the line parse (the server's text exactly, else
    no line); the notices parse; one GET when the view opens, only with
    the books session's cookie; no line on null, on 401 and on failure;
    Prepare posts once with the csrf header and opens the inbox; a
    second press while one runs is dropped; the texts of the kinds not
    prepared stay as notices; a failed prepare keeps the line and says
    so; dispose; and the draw (the text with Prepare, without it when
    nothing is due, nothing without a line, the notices under the button).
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
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=browser", "--isolate",
         "--preload", "./happydom.ts",
         "--preload", "./src/session/requests/books-inbox-tsx-preload.ts",
         "./src/session/requests/books-due-work.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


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
