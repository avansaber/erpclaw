"""A chat that runs in another folder than the page asks for says so in the conversation.

The chat server answers only for the folder it runs in: its allow list refuses every request that names another
folder (patches 15 and 27). The page opens a new conversation in the folder of the server's project, and for a chat
started inside a git repository that is the repository's root. Then every request of the new conversation was
refused, its send turned for ever, and only the server's output said "refused folder".

Patch 50 shows one plain line in the new conversation: which folder the page asks for, which folder the chat runs
in, and to start the chat again in the work folder of the guide. The folder check stays as it is: the line comes
from two location reads of the page, and the refusal still comes.

The bun case runs the patch's own test in the patched source (``OPENCODE_SRC_DIR`` or ``~/v3/opencode-src``). The
live case needs ``ERPCLAW_CHAT_PATH`` (the built program), Chromium and the source's installed packages; it starts
the chat in a work folder inside a made-up git repository, with the scripted model and the stand-in books.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, bun_environment, make_tree, passed_test_names, remove_tree  # noqa: E402
from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import _browser_dir, _chromium_exe, _resolve_bun, _resolve_chat_binary  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "50-erpclaw-folder-line.patch"
README = PATCHES / "README.md"
LINE_FILE = "packages/app/src/new-session/erpclaw-folder-line.tsx"
LINE_TEST = "packages/app/src/new-session/erpclaw-folder-line.test.ts"
VIEW = "packages/app/src/new-session/view.tsx"
CASES = [
    "another folder that the server refuses gets the line with both folders",
    "the chat's own folder, also with a trailing slash, gets no line and no second read",
    "another folder that the server admits gets no line",
    "no line when the server's own folder cannot be read",
]
ALLOW_LIST = "packages/server/src/erpclaw-allow-list.ts"


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def test_the_patch_adds_the_line_only_and_the_readme_names_it():
    assert _patch_files(PATCH) == [LINE_TEST, LINE_FILE, VIEW]
    text = PATCH.read_text(encoding="utf-8")
    # Only lines are added: nothing of the page or of the server's check is taken away.
    assert not [line for line in text.splitlines() if line.startswith("-") and not line.startswith("---")]
    assert "start it again in the work " in text and "<ErpclawFolderLine />" in text
    # The server's folder check is in no part of this patch.
    for patch in sorted(PATCHES.glob("*.patch")):
        if patch != PATCH:
            assert "erpclaw-folder-line" not in patch.read_text(encoding="utf-8"), patch.name
    assert ALLOW_LIST not in _patch_files(PATCH)
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("one plain line", "work folder of the guide", "The folder check stays as it is"):
        assert words in line, words


def test_bun_the_line_shows_only_for_a_folder_that_the_server_refuses(tmp_path, request):
    bun = _resolve_bun()
    tree = make_tree(tmp_path / "src", PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    request.addfinalizer(lambda: remove_tree(tree))
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    report = tmp_path / "folder.xml"
    done = subprocess.run([bun, "test", "--conditions=solid", "--isolate", "--preload", "../ui/test/solid-jsx.ts",
                           "--preload", "./happydom.ts", str(Path(LINE_TEST).relative_to("packages/app")),
                           "--reporter=junit", f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / "app", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    assert sorted(passed_test_names(report)) == sorted(CASES), out[-3000:]


BROWSER_SCRIPT = r"""
// Opens a new conversation and sends a message. Reads env (FOLDER_URL,
// FOLDER_EXE) and prints "FOLDER-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.FOLDER_EXE })
  const result: Record<string, unknown> = { ok: false }
  const calls: string[] = []
  try {
    const page = await (await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })).newPage()
    const origin = new URL(process.env.FOLDER_URL ?? "").origin
    page.on("response", (res: any) => {
      const url = new URL(res.url())
      if (url.origin === origin && url.pathname.startsWith("/api/")) calls.push(`${res.status()} ${res.request().method()} ${url.pathname}${url.search}`)
    })
    await page.goto(process.env.FOLDER_URL ?? "", { waitUntil: "domcontentloaded", timeout: 60000 })
    const start = page.locator('button[aria-label="New session"]').first()
    await start.waitFor({ timeout: 60000 })
    await page.waitForTimeout(2000)
    await start.click({ timeout: 10000 })
    await page.waitForURL(/\/new-session/, { timeout: 30000 })
    const box = page.locator('[contenteditable="true"]').first()
    await box.waitFor({ timeout: 60000 })
    await box.click()
    await page.keyboard.type("Who owes me money?")
    await page.keyboard.press("Enter")
    const line = page.locator('[data-component="erpclaw-folder-line"]')
    try {
      await line.waitFor({ timeout: 20000 })
      result.line = await line.innerText()
      result.role = await line.getAttribute("role")
    } catch {
      result.line = null
    }
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 2000)
  } finally {
    result.calls = calls
    console.log("FOLDER-RESULT " + JSON.stringify(result))
    await browser.close()
  }
}

main()
"""


def _git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                   check=True, capture_output=True, text=True)


def test_live_a_chat_started_inside_a_git_repository_says_so_in_the_new_conversation(tmp_path):
    from tests import books_standin
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    work = _browser_dir(tmp_path)
    (work / "folder.ts").write_text(BROWSER_SCRIPT, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    (repo / "notes.txt").write_text("made-up\n", encoding="utf-8")
    _git(repo, "add", "notes.txt")
    _git(repo, "commit", "--quiet", "-m", "first")
    mock, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 4)
    chat = chatdrive.Chat(
        chat_path=chat_path, books_url=books_standin.url(), books_token="made-up-token", books_today="2026-11-22",
        trial_dir=str(repo / "trial"),
        settings=S.render(books_url=books_standin.url(), model="mock/mock-small", mock_url=mock_url), keep_keys=())
    try:
        chat.start()
        own = os.path.realpath(chat._work_dir)
        token = base64.b64encode(f"opencode:{chat._password}".encode()).decode()
        env = dict(os.environ, FOLDER_EXE=_chromium_exe(),
                   FOLDER_URL=f"{chat._base_url}/?auth_token={urllib.parse.quote(token)}")
        r = subprocess.run([_resolve_bun(), "folder.ts"], cwd=work, capture_output=True, text=True, timeout=300,
                           env=env)
        output = chat._drain.text() if chat._drain is not None else ""
    finally:
        chat.stop()
        mock.shutdown()
        mock.server_close()
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("FOLDER-RESULT "):] for line in out.splitlines() if line.startswith("FOLDER-RESULT ")]
    assert found, out[-3000:]
    seen = json.loads(found[-1])
    assert seen["ok"], seen
    page = os.path.realpath(repo)
    assert seen["line"] == (
        f"This page asks for the folder {page}, but this chat runs in {own} and answers only for that folder, so "
        "nothing can be sent. Stop the chat (Ctrl and C where erpclaw serve runs) and start it again in the work "
        "folder of the guide (step 8), a folder of its own."), seen
    assert seen["role"] == "alert"
    # The check is as strict as before: the page's folder is still refused, and the server's output says so.
    asked = urllib.parse.quote(page, safe="")
    assert any(call.startswith("403 GET /api/location?") and asked in call for call in seen["calls"]), seen["calls"]
    assert "refused folder" in output
    # Nothing reached the model.
    assert mock.requests == []
