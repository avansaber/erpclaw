"""A tab that stays open comes back at its own conversation after an update.

The page worker of a new build opens each open page of an older build again (patch 51). It opened each page at the
address that the worker knows of it: the address the page was first loaded at. The app moves into a conversation
inside the page, without loading it again, so a tab that stood in a conversation came back at the start page. Patch 54
waits for the page's next request of its own (the page asks the chat server every few seconds) and opens the page
again at the address that request carries, the address the tab shows now. Typed text that was not sent stays.

The live case keeps one browser profile with one tab open across an update of the chat program at the same address:
the tab signs in with the chat password, moves into a conversation and holds half a sentence; then the chat server
starts again with the newer build, and a second tab is opened. The first tab must show the newer build, at its
conversation, with its half sentence. It needs ``ERPCLAW_CHAT_PATH`` (the built program), Chromium, and the pinned
source with its packages installed; the older build (every patch before 53) is built from that source.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, bun_environment, make_tree, remove_tree  # noqa: E402
from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import _browser_dir, _chromium_exe, _resolve_bun, _resolve_chat_binary  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "54-erpclaw-tab-place.patch"
README = PATCHES / "README.md"
TAKE_OVER = "packages/app/public/erpclaw-worker-take-over.js"
HALF = "half a sentence about"


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def test_the_patch_opens_each_page_at_its_own_address_and_the_readme_names_it():
    assert _patch_files(PATCH) == [TAKE_OVER]
    text = PATCH.read_text(encoding="utf-8")
    added = "\n".join(line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    # The page's address comes from a request of the page's own script, of this origin only.
    for words in ("event.request.referrer", 'event.request.destination !== ""', "self.location.origin"):
        assert words in added, words
    # No timer opens a page at the address it was first loaded at: a page opens again when it next asks.
    assert "setTimeout" not in added
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("the address it shows now",
                  "opens again at its own address when it next asks the chat server for something", "Typed text"):
        assert words in line, words


TABS_SCRIPT = r"""
// One browser profile, open across an update. Reads env TABS_DIR, TABS_EXE, TABS_START, TABS_PASSWORD,
// TABS_SESSION_PATH, TABS_HALF; waits for the file "go" (the newer build's address) and prints "TABS-RESULT {...}".
import { chromium } from "@playwright/test"
import { existsSync, readFileSync, writeFileSync } from "node:fs"

const dir = process.env.TABS_DIR ?? ""
const until = async (name: string) => {
  const end = Date.now() + 180000
  while (!existsSync(`${dir}/${name}`)) {
    if (Date.now() > end) throw new Error(`no ${name}`)
    await new Promise((done) => setTimeout(done, 200))
  }
}
const scripts = (page: any) =>
  page.evaluate(() => Array.from(document.querySelectorAll("script[src]")).map((s) => (s as HTMLScriptElement).getAttribute("src") ?? ""))

async function main() {
  const context = await chromium.launchPersistentContext(`${dir}/profile`, {
    executablePath: process.env.TABS_EXE,
    viewport: { width: 1280, height: 900 },
  })
  const result: Record<string, unknown> = { ok: false, stage: "start" }
  try {
    const tab = await context.newPage()
    let loads = 0
    tab.on("load", () => (loads += 1))
    await tab.goto(process.env.TABS_START ?? "", { waitUntil: "load", timeout: 60000 })
    // The person signs in on the page with the chat password.
    const screen = tab.locator('main[data-component="connect-server"]')
    await screen.waitFor({ timeout: 60000 })
    await tab.locator("#server-connect-password").fill(process.env.TABS_PASSWORD ?? "")
    await screen.locator('button[type="submit"]').click()
    await screen.waitFor({ state: "detached", timeout: 60000 })
    await tab.evaluate(async () => {
      const registration = await navigator.serviceWorker.ready
      const worker = registration.active
      if (worker && worker.state !== "activated")
        await new Promise((done) => worker.addEventListener("statechange", () => worker.state === "activated" && done(null)))
    })
    result.stage = "signed in"
    // The app's own move into the conversation: the page is not loaded again.
    await tab.evaluate((path: string) => {
      history.pushState(null, "", path)
      dispatchEvent(new PopStateEvent("popstate"))
    }, process.env.TABS_SESSION_PATH ?? "")
    const editor = tab.locator('[data-component="composer-editor"]').first()
    await editor.waitFor({ timeout: 60000 })
    await editor.click()
    await tab.keyboard.type(process.env.TABS_HALF ?? "")
    await tab.waitForTimeout(1500)
    result.before = { address: tab.url(), scripts: await scripts(tab), loads }
    result.stage = "in the conversation"
    writeFileSync(`${dir}/ready`, "1")

    await until("go")
    const second = await context.newPage()
    await second.goto(readFileSync(`${dir}/go`, "utf8"), { waitUntil: "load", timeout: 60000 })
    result.stage = "second tab"
    const loadsBefore = loads
    const end = Date.now() + 90000
    while (loads === loadsBefore && Date.now() < end) await tab.waitForTimeout(500)
    result.reopened = loads > loadsBefore
    await tab.locator('[data-component="composer-editor"]').first().waitFor({ timeout: 60000 }).catch(() => undefined)
    await tab.waitForTimeout(2000)
    result.after = {
      address: tab.url(),
      scripts: await scripts(tab).catch(() => null),
      text: await tab.locator('[data-component="composer-editor"]').first().innerText().catch(() => null),
    }
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 2000)
  } finally {
    console.log("TABS-RESULT " + JSON.stringify(result))
    await context.close()
  }
}

main()
"""


def _older_build(tmp_path: Path, request) -> str:
    """The chat program built from every patch before 53: the page and the page worker of the build before."""
    bun = _resolve_bun()
    patches = [one for one in sorted(PATCHES.glob("*.patch"), key=lambda p: p.name) if one.name < "53"]
    tree = make_tree(tmp_path / "older-src", PIN, patches)
    request.addfinalizer(lambda: remove_tree(tree))
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    env.update(OPENCODE_CHANNEL="erpclaw", OPENCODE_TARGET="linux-x64")
    done = subprocess.run([bun, "run", "packages/cli/script/build.ts"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=900)
    program = tree / "packages" / "cli" / "dist" / "cli-linux-x64" / "bin" / "opencode"
    assert done.returncode == 0 and program.is_file(), ((done.stdout or "") + (done.stderr or ""))[-3000:]
    return str(program)


def _served_scripts(base: str) -> list[str]:
    import re

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"{base}/", timeout=30) as response:
        return re.findall(r'<script[^>]* src="([^"]+)"', response.read().decode("utf-8", "replace"))


class _OnePassword:
    """The chat keeps its password across the update, as a person's chat does."""

    @staticmethod
    def token_urlsafe(_size: int) -> str:
        return "made-up-chat-password-of-this-test"


def test_live_a_tab_that_stays_open_comes_back_at_its_own_conversation(tmp_path, request, monkeypatch):
    from tests import books_standin
    from tests.support import chatdrive

    new_program = _resolve_chat_binary()
    if os.uname().sysname != "Linux" or os.uname().machine != "x86_64":
        pytest.skip("the older build is made for linux-x64")
    older_program = _older_build(tmp_path, request)
    work = _browser_dir(tmp_path)
    (work / "tabs.ts").write_text(TABS_SCRIPT, encoding="utf-8")
    # The same address and password for both builds: the browser keeps one worker per address.
    port = chatdrive._free_port()
    monkeypatch.setattr(chatdrive, "_free_port", lambda: port)
    monkeypatch.setattr(chatdrive, "secrets", _OnePassword)
    mock, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 4)
    control = tmp_path / "tabs"
    control.mkdir()

    def chat_of(program: str):
        chat = chatdrive.Chat(
            chat_path=program, books_url=books_standin.url(), books_token="made-up-token",
            books_today="2026-11-22", trial_dir=str(tmp_path / "trial"),
            settings=S.render(books_url=books_standin.url(), model="mock/mock-small", mock_url=mock_url),
            keep_keys=())
        chat.start()
        return chat

    chat = browser = None
    try:
        chat = chat_of(older_program)
        older_scripts = _served_scripts(chat._base_url)
        sid = chat.session("tab", {"providerID": "mock", "id": "mock-small"})
        key = base64.urlsafe_b64encode(chat._base_url.encode()).decode().rstrip("=")
        env = dict(os.environ, TABS_DIR=str(control), TABS_EXE=_chromium_exe(), TABS_START=f"{chat._base_url}/",
                   TABS_PASSWORD=chat._password, TABS_SESSION_PATH=f"/server/{key}/session/{sid}", TABS_HALF=HALF)
        browser = subprocess.Popen([_resolve_bun(), "tabs.ts"], cwd=work, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        deadline = time.time() + 240
        while not (control / "ready").exists() and browser.poll() is None and time.time() < deadline:
            time.sleep(0.2)
        chat.stop()
        chat = chat_of(new_program)
        new_scripts = _served_scripts(chat._base_url)
        (control / "go").write_text(f"{chat._base_url}/", encoding="utf-8")
        out = browser.communicate(timeout=300)[0]
        browser = None
    finally:
        if browser is not None:
            browser.kill()
            browser.wait()
        if chat is not None:
            chat.stop()
        mock.shutdown()
        mock.server_close()
    found = [line[len("TABS-RESULT "):] for line in out.splitlines() if line.startswith("TABS-RESULT ")]
    assert found, out[-3000:]
    seen = json.loads(found[-1])
    assert seen["ok"], seen
    assert older_scripts != new_scripts, (older_scripts, new_scripts)
    before, after = seen["before"], seen["after"]
    assert before["scripts"] == older_scripts and before["address"].endswith(env["TABS_SESSION_PATH"]), seen
    # The tab was opened again by the new worker, shows the newer build, at its conversation, with its half sentence.
    assert seen["reopened"] and after["scripts"] == new_scripts, seen
    assert after["address"] == before["address"], seen
    assert HALF in (after["text"] or ""), seen
