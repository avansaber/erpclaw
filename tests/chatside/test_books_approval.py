"""The web app knows a books card in the dock.

A change tool makes a card, the books server sends an MCP URL request with
the link ``<public url>/a/<token>``, the chat core turns it into a form with
one external field, and the dock used to show the raw link. Now
``books-approval.ts`` detects that exact shape (fail closed), Submit and its
Cmd/Ctrl+Enter shortcut do nothing for it, Dismiss and Escape cancel the
form as today (which declines the card), and every text shows only the
URL's origin. Only the books server's completion notice settles it.

The ``bun test`` file beside ``books-approval.ts`` runs here inside pytest,
on a copy of the pinned source with every patch applied in name order.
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

PATCH = REPO / "chatside" / "patches" / "09-erpclaw-books-approval.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BOOKS_APPROVAL = "packages/app/src/session/requests/books-approval.ts"
BOOKS_TEST = "packages/app/src/session/requests/books-approval.test.ts"
DOCK = "packages/app/src/session/requests/session-elicitation-dock.tsx"
CONTROLLER = "packages/app/src/session/requests/elicitation-controller.ts"
AUTO_APPROVE = "packages/app/src/session/requests/auto-approve.ts"

EXPECTED_BUN_PASS = 22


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
    pytest.skip("bun is missing: the books-approval bun test needs it")


def test_patch_exists_and_names_the_books_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "09-erpclaw-books-approval.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-approval.ts", "books-approval.test.ts",
                 "session-elicitation-dock.tsx", "elicitation-controller.ts"):
        assert name in r.stdout, r.stdout
    assert "auto-approve" not in r.stdout, r.stdout


def test_patches_readme_names_the_new_patch():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-approval-clean") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    return dst


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-approval-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def test_pin_shows_the_raw_link_and_knows_no_books_card(clean_tree):
    assert not (clean_tree / BOOKS_APPROVAL).exists()
    dock = (clean_tree / DOCK).read_text(encoding="utf-8")
    assert "books-approval" not in dock
    assert "{external().url}" in dock
    controller = (clean_tree / CONTROLLER).read_text(encoding="utf-8")
    assert "isBooksApproval" not in controller


def test_patched_source_holds_the_detect(patched_tree):
    src = (patched_tree / BOOKS_APPROVAL).read_text(encoding="utf-8")
    assert "export function isBooksApproval" in src
    for part in ('"mcp-elicitation"', '"books"', "elicitationID",
                 '"external"', '"elicitation"', '"/a/"'):
        assert part in src, part
    assert (patched_tree / BOOKS_TEST).is_file()


def test_bun_detect_origin_and_controller_behaviour(patched_tree):
    """The bun suite beside books-approval.ts, on the patched tree.

    It holds one test per detect case (the exact shape, then
    each single change of it), the origin-only line and helpers, and the
    controller with a recording stand-in API: reply sends nothing for a
    books card, dismiss sends the form cancel and nothing else, and a
    form that is not a books card answers as today.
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
        [bun, "test", "--conditions=solid", "--isolate",
         "--preload", "../ui/test/solid-jsx.ts",
         "--preload", "./happydom.ts",
         "./src/session/requests/books-approval.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


def test_dock_submit_and_shortcut_do_nothing_for_a_books_card(patched_tree):
    """Submit and Cmd/Ctrl+Enter go through the guarded submit only."""
    dock = (patched_tree / DOCK).read_text(encoding="utf-8")
    assert "if (!isBooksCard()) dock.reply()" in dock
    assert "onClick={submit}" in dock
    assert "onClick={dock.reply}" not in dock
    shortcut = dock[dock.index('event.key === "Enter"'):dock.index("header={")]
    assert "submit()" in shortcut
    assert "dock.reply()" not in shortcut


def test_dock_dismiss_and_escape_cancel_as_today(patched_tree):
    """Dismiss and Escape still cancel the form, unguarded."""
    dock = (patched_tree / DOCK).read_text(encoding="utf-8")
    assert "onClick={dock.dismiss}" in dock
    escape = dock[dock.index('event.key === "Escape"'):dock.index('event.key === "Enter"')]
    assert "dock.dismiss()" in escape
    assert "isBooksCard" not in escape


def test_controller_sends_no_reply_for_a_books_card(patched_tree):
    """reply() returns before any send; cancel keeps only its target."""
    controller = (patched_tree / CONTROLLER).read_text(encoding="utf-8")
    assert "isBooksApproval(untrack(input.request))" in controller
    reply = controller[controller.index("reply() {"):controller.index("dismiss:")]
    assert reply.index("isBooksApproval") < reply.index("dispatch({")
    assert "input.forms.cancel(target, request.location)" in controller
    lowered = controller.lower()
    assert "csrf" not in lowered
    assert "version" not in lowered


def test_auto_approve_leaves_books_cards_alone(patched_tree):
    """The auto-approver answers permission requests only, never forms."""
    auto = (patched_tree / AUTO_APPROVE).read_text(encoding="utf-8")
    assert "permission.asked" in auto
    for part in ("books", "elicitation", "FormInfo", "form.reply", "form.cancel"):
        assert part not in auto, part


def test_no_dock_text_for_a_books_card_holds_the_token(patched_tree):
    """The books branch renders the origin-only line; raw URLs never render."""
    dock = (patched_tree / DOCK).read_text(encoding="utf-8")
    line = (patched_tree / BOOKS_APPROVAL).read_text(encoding="utf-8")
    assert "booksApprovalLine(external().url)" in dock
    assert "The card waits on the books page." in line
    assert "{displayExternalUrl(external().url)}" in dock
    assert "{external().url}" not in dock
    assert dock.count("external().url") == 3, dock.count("external().url")
    for lineno, line in enumerate(dock.splitlines(), start=1):
        if "external().url" in line:
            assert "title=" not in line and "aria-" not in line, lineno


def test_patch_applies_after_the_other_patches(tmp_path):
    src = _resolve_source_dir()
    dst = tmp_path / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    pin = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", pin])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
