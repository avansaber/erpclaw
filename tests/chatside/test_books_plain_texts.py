"""Plain texts on the books sign-in card and the card's recovery states.

The chat side maps each books answer key to one plain sentence for the
person. It never shows a raw key, and it never says whether the name, the
code, the expiry or a used code was wrong. The sign-in card leads with the
card's 401 line; after sign-out the page shows the signed-out line; a
``too_old`` card shows the expired text with the Expired pill; and a Yes
that gets no answer keeps the buttons disabled with the checking line and
fetches the card until the server gives a state, never resending the Yes.
No and Change keep today's behaviour. The model's messages do not change:
these texts are shown to the person only.

Static checks and the ``bun`` suite beside the new test file run on a copy
of the pinned source with every patch applied in name order. The live check
needs ``ERPCLAW_CHAT_PATH`` (the built program): with the stand-in model
and made-up books, a wrong code on the sign-in card shows the invalid
sentence and no raw key.
"""
from __future__ import annotations

import json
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
from test_books_card import (  # noqa: E402
    INVOICE_FIELDS,
    _browser_dir,
    _chromium_exe,
    _session_url,
    _start_world,
    _stop_world,
    _wait_for_form,
)

PATCH = REPO / "chatside" / "patches" / "16-erpclaw-books-plain-texts.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BOOKS_SIGN_IN = "packages/app/src/session/requests/books-sign-in.ts"
BOOKS_CARD = "packages/app/src/session/requests/books-card.ts"
BOOKS_PLAIN_TEST = "packages/app/src/session/requests/books-plain-texts.test.ts"
BOOKS_SIGN_IN_TEST = "packages/app/src/session/requests/books-sign-in.test.ts"
BOOKS_CARD_TEST = "packages/app/src/session/requests/books-card.test.ts"

EXPECTED_BUN_PASS = 13

INVALID_LINE = ("That name or code does not work. Check it, or ask for a new code. "
                "This is your books sign-in code, not your chat password.")
LEAD_LINE = "Sign in to answer this card. Your task is still here."
SIGNED_OUT_LINE = "You signed out of the books. The chat stays open."
EXPIRED_LINE = "This card expired. Nothing was posted. Ask again in the chat for a fresh card."
CHECKING_LINE = "Checking the result. Do not answer again."
FAILED_LINE = "Unable to sign in. Please try again."

WRONG_CODE = "texts-wrong-code-7"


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
    pytest.skip("bun is missing: the plain-texts bun test needs it")


def test_patch_exists_and_names_only_the_plain_texts_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "16-erpclaw-books-plain-texts.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-sign-in.ts", "books-card.ts",
                 "books-plain-texts.test.ts",
                 "books-sign-in.test.ts", "books-card.test.ts"):
        assert name in r.stdout, r.stdout
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    assert len(files) == 5, files
    for name in files:
        # git shortens long names with "..."; the tail still names the folder.
        assert "session/requests/" in name, name


def test_patches_readme_names_the_new_patch_in_order():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    before = text.index("15-erpclaw-allow-list.patch")
    here = text.index(PATCH.name)
    assert before < here, "patch 16 must sit after 15"


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-texts-clean") / "src"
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
    dst = tmp_path_factory.mktemp("opencode-texts-patched") / "src"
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


def test_pin_knows_no_plain_texts(clean_tree):
    assert not (clean_tree / BOOKS_PLAIN_TEST).exists()


def test_stub_types_stay_as_they_are(patched_tree):
    """The sign-in stub interface keeps every name and type (pinned by the card and sign-in tests)."""
    text = (patched_tree / BOOKS_SIGN_IN).read_text(encoding="utf-8")
    assert ("export type BooksFetch = "
            "(path: string, init?: RequestInit) => Promise<Response>") in text
    assert ("export type BooksSignIn = { show(fetchBooks: BooksFetch): Promise<boolean>; "
            "signOut(fetchBooks: BooksFetch): Promise<void> }") in text


def test_no_raw_key_reaches_the_person(patched_tree):
    sign_in = (patched_tree / BOOKS_SIGN_IN).read_text(encoding="utf-8")
    for line in (INVALID_LINE, FAILED_LINE, LEAD_LINE, SIGNED_OUT_LINE):
        assert line in sign_in, line
    # The mapping is by the answer's key only: one table row, and the raw
    # assignment of the key to the alert is gone.
    assert "BOOKS_SIGN_IN_ERROR_TEXT" in sign_in
    assert "error.textContent = typeof body.error" not in sign_in
    assert sign_in.count("invalid_sign_in") == 1, sign_in.count("invalid_sign_in")
    assert "sign_in_needed" not in sign_in
    assert "forged_request" not in sign_in
    card = (patched_tree / BOOKS_CARD).read_text(encoding="utf-8")
    for line in (LEAD_LINE, EXPIRED_LINE, CHECKING_LINE):
        assert line in card, line
    assert "BOOKS_CARD_VERIFY_MS" in card
    assert "verifyYes" in card
    assert '"Expired"' in card
    assert '"Too old"' not in card
    assert "Sign in to the books to answer this card." not in card
    assert "This card is too old. Ask again in the chat." not in card


def _link_modules(patched_tree, src) -> None:
    for rel in ["node_modules", *[f"packages/{p}/node_modules"
                                   for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)


def test_bun_each_answer_maps_to_one_plain_sentence(patched_tree):
    """The bun suite beside books-plain-texts.test.ts, on the patched tree.

    One behaviour each: each sign-in answer maps to its
    sentence with no raw key or typed code in any alert; the sign-in card
    leads with the card's 401 line and a declined sign-in leaves the same
    line on the card; sign-out leaves its line; a ``too_old`` card shows
    the expired text with the Expired pill; Yes is disabled from the first
    click and a lost connection after Yes checks the result with no second
    Yes; No and Change keep today's behaviour.
    """
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=solid", "--isolate",
         "--preload", "../ui/test/solid-jsx.ts",
         "--preload", "./happydom.ts",
         "./src/session/requests/books-plain-texts.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


def test_bun_sign_in_and_card_suites_still_pass(patched_tree):
    """The two suites patch 16 edits one line of each stay green.

    Their own pass counts are pinned by the card and sign-in suites, not here.
    """
    bun = _resolve_bun()
    src = _resolve_source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    _link_modules(patched_tree, src)
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "src/session/requests/books-sign-in.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    assert "0 fail" in (r.stdout + r.stderr), r.stdout + r.stderr
    r = subprocess.run(
        [bun, "test", "--conditions=solid", "--isolate",
         "--preload", "../ui/test/solid-jsx.ts",
         "--preload", "./happydom.ts",
         "./src/session/requests/books-card.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    assert "0 fail" in (r.stdout + r.stderr), r.stdout + r.stderr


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


# ---------------------------------------------------------------------------
# Live: the built program shows the invalid sentence for a wrong code, with
# the stand-in model and made-up books.
# ---------------------------------------------------------------------------

BROWSER_SCRIPT = r"""
// Live check: a wrong code on the books sign-in card shows the
// invalid sentence and no raw key. Reads env (TEXTS_URL, TEXTS_EXE,
// TEXTS_EXPECT) and prints "TEXTS-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.TEXTS_URL ?? ""
const exe = process.env.TEXTS_EXE ?? ""
const expected = JSON.parse(process.env.TEXTS_EXPECT ?? "{}")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker: the pin's own browser tests block them, and the
    // /sw.js fetch at start otherwise fails now and then on a loaded
    // machine, which the pageerror check below would blame on the card.
    const context = await browser.newContext({ serviceWorkers: "block" })
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const dialog = page.locator('[role="dialog"][aria-label="Sign in to books"]')
    await dialog.waitFor({ timeout: 90000 })
    await dialog.locator('[name="name"]').fill(expected.name ?? "", { timeout: 10000 })
    await dialog.locator('[name="code"]').fill(expected.code ?? "", { timeout: 10000 })
    await dialog.locator('button[type="submit"]').click({ timeout: 10000 })
    const alert = dialog.locator('[role="alert"]', { hasText: "That name or code does not work" })
    await alert.waitFor({ timeout: 30000 })
    const result: Record<string, unknown> = {
      ok: true,
      pageerrors,
      alertText: await alert.innerText().catch(() => ""),
      dialogText: await dialog.innerText().catch(() => ""),
      bodyText: ((await page.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 30000),
    }
    console.log("TEXTS-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("TEXTS-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live-texts.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["TEXTS_URL"] = url
    env["TEXTS_EXE"] = _chromium_exe()
    env["TEXTS_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live-texts.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("TEXTS-RESULT "):] for line in out.splitlines()
             if line.startswith("TEXTS-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_wrong_code_shows_the_invalid_sentence_and_no_raw_key(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "plain", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        # No books cookies: the card's first call answers 401 and the
        # sign-in card opens by itself.
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            {"name": "owner", "code": WRONG_CODE})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen.get("alertText") == INVALID_LINE, seen
        assert LEAD_LINE in (seen.get("dialogText") or ""), seen
        assert "invalid_sign_in" not in (seen.get("bodyText") or ""), seen
        assert WRONG_CODE not in (seen.get("alertText") or ""), seen
    finally:
        _stop_world(books, chat, mock_server, server_proc)
