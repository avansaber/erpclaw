"""The first sign-in on the chat page asks for the chat password at once.

The chat server asks for its password. Its page opens with the password field
(the server's address already filled in), not with the pairing link, and it
shows no sentence on the pairing link or on how to see the password on the
server's computer. Typing the chat password and pressing Connect signs in.
The live check runs the real built program in a real browser, on loopback.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from _opencode_tree import make_tree, remove_tree  # noqa: E402
from test_allow_list import _chromium_exe, _resolve_bun  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402
from test_no_fallback import _resolve_chat_binary  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "45-erpclaw-password-first.patch"
README = PATCHES / "README.md"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

PAGE_SCRIPT = r"""
// Opens the chat page with no sign-in, reads what the sign-in page shows, then signs in with the chat password.
// Prints "SIGNIN-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.SIGNIN_EXE })
  const result: Record<string, unknown> = { ok: false }
  try {
    const page = await (await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })).newPage()
    await page.goto(process.env.SIGNIN_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    await page.locator('main[data-component="connect-server"]').waitFor({ timeout: 60000 })
    await page.waitForTimeout(1000)
    const screen = page.locator('main[data-component="connect-server"]')
    result.text = await screen.innerText()
    result.password = await page.locator("#server-connect-password").count()
    result.link = await page.locator("#server-connect-link").count()
    result.address = (await page.locator("#server-connect-url").count()) ? await page.locator("#server-connect-url").inputValue() : null
    if (result.password) {
      await page.locator("#server-connect-password").fill(process.env.SIGNIN_PASSWORD ?? "")
      await screen.locator('button[type="submit"]').click()
      await page.locator('main[data-component="connect-server"]').waitFor({ state: "detached", timeout: 60000 })
      result.signedIn = true
    }
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 2000)
  } finally {
    console.log("SIGNIN-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main()
"""


def test_live_the_page_opens_with_the_password_field_and_signs_in_with_the_chat_password(tmp_path):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    exe = _chromium_exe()
    mods = _resolve_source_dir() / "packages" / "app" / "node_modules"
    if not (mods / "@playwright" / "test" / "package.json").is_file():
        pytest.skip("opencode source folder has no installed @playwright/test")
    work = tmp_path / "signin-browser"
    work.mkdir()
    (work / "node_modules").symlink_to(mods)
    (work / "page.ts").write_text(PAGE_SCRIPT, encoding="utf-8")
    mock_server, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 2)
    books = __import__("tests.books_standin", fromlist=["url"]).url()
    chat = chatdrive.Chat(
        chat_path=chat_path, books_url=books, books_token="made-up-books-token-" + secrets.token_hex(8),
        books_today="2026-11-22", trial_dir=str(tmp_path / "trial"),
        settings=S.render(books_url=books, model="mock/mock-small", mock_url=mock_url), keep_keys=())
    try:
        chat.start()
        env = dict(os.environ, SIGNIN_EXE=exe, SIGNIN_URL=chat._base_url + "/", SIGNIN_PASSWORD=chat._password)
        r = subprocess.run([_resolve_bun(), "page.ts"], cwd=work, capture_output=True, text=True, timeout=300,
                           env=env)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        found = [line[len("SIGNIN-RESULT "):] for line in out.splitlines() if line.startswith("SIGNIN-RESULT ")]
        assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:].replace(chat._password, '***')}"
        data = json.loads(found[-1])
        assert data.get("ok"), json.dumps(data)[:4000].replace(chat._password, "***")
        assert data["password"] == 1 and data["link"] == 0, data
        assert data["address"] and data["address"].rstrip("/") == chat._base_url.rstrip("/"), data
        text = data["text"]
        assert "Paste the pairing link" not in text, text
        assert "service get password" not in text, text
        assert data.get("signedIn") is True, data
    finally:
        chat.stop()
        mock_server.shutdown()
        mock_server.server_close()


def test_patch_is_small_and_readme_names_it():
    lines = PATCH.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 40, len(lines)
    assert PATCH.name in README.read_text(encoding="utf-8")


def test_patch_applies_after_the_other_patches(tmp_path, request):
    dst = tmp_path / "src"
    make_tree(dst, PIN)
    request.addfinalizer(lambda: remove_tree(dst))
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        r = subprocess.run(["git", "-C", str(dst), "apply", str(one)], capture_output=True, text=True)
        assert r.returncode == 0, f"{one.name}: {r.stderr.strip()[-2000:]}"
