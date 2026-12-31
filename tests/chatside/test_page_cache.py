"""Each open of the chat page asks the chat server for the start page, and a new build's page worker takes over at once.

The page's worker kept every built file in its cache, the start page among them, and answered each open of the page
from that cache. A new worker waited until every tab of the old one was closed, so after an update the page of the
older build could show at several opens. The chat server also let the browser keep every file without a fingerprint in
its name (the theme script, the manifest, the icons) for a year.

Patch 51 keeps only the files with a fingerprint in their name (the build's ``_assets/``) in the worker's cache, and
the worker no longer answers an open of the page: each open asks the chat server for the start page. The server sends
every file without a fingerprint with ``no-cache``, so the browser asks again each time. A new build's worker takes
over at once and opens each page of an older build again; the older worker still answers the first open after the
update from its cache, so that open shows the older page until the new worker opens it again.

The bun case runs the patch's own test in the patched source. The live cases need ``ERPCLAW_CHAT_PATH`` (the built
program), Chromium and the source's installed packages. One lets the worker install, opens the page again, and looks
where each answer came from. The other builds the chat program without this patch, opens its page in a browser
profile, starts the built program on the same address, and looks which build each open shows.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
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
PATCH = PATCHES / "51-erpclaw-page-cache.patch"
README = PATCHES / "README.md"
WORKER = "packages/app/vite.pwa.ts"
WEB_UI = "packages/cli/src/services/web-ui.ts"
CACHE_TEST = "packages/cli/test/erpclaw-page-cache.test.ts"
TAKE_OVER = "packages/app/public/erpclaw-worker-take-over.js"
CASE = "the start page and every file without a fingerprint are asked for again; fingerprinted files stay"


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def _added(name: str) -> str:
    out: list[str] = []
    inside = False
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def test_the_patch_keeps_only_fingerprinted_files_and_the_readme_names_it():
    assert _patch_files(PATCH) == [TAKE_OVER, WORKER, WEB_UI, CACHE_TEST]
    worker = _added(WORKER)
    # A new build's worker takes over at once and loads the script that opens each page of an older build again.
    for line in ("      clientsClaim: true,", "      skipWaiting: true,",
                 '      importScripts: ["erpclaw-worker-take-over.js"],'):
        assert line in worker, line
    take_over = _added(TAKE_OVER)
    assert "self.registration.active !== null" in take_over and "page.navigate(page.url)" in take_over
    assert 'globPatterns: ["_assets/**/*"],' in worker
    # The plugin adds a navigation fallback to index.html unless it is switched off.
    assert "      navigateFallback: null," in worker
    removed = [line[1:] for line in PATCH.read_text(encoding="utf-8").splitlines()
               if line.startswith("-") and not line.startswith("---")]
    assert '      navigateFallback: "/index.html",' in removed
    assert '  const revalidate = !name.startsWith("_assets/")' in _added(WEB_UI)
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("start page", "fingerprint", "no-cache", "takes over at once",
                  "may show it once or twice more", "close every tab of the chat page and open it again"):
        assert words in line, words


def test_bun_only_files_with_a_fingerprint_may_stay_in_the_browsers_cache(tmp_path, request):
    bun = _resolve_bun()
    tree = make_tree(tmp_path / "src", PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    request.addfinalizer(lambda: remove_tree(tree))
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    report = tmp_path / "cache.xml"
    done = subprocess.run([bun, "test", str(Path(CACHE_TEST).relative_to("packages/cli")), "--reporter=junit",
                           f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / "cli", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    assert passed_test_names(report) == [CASE], out[-3000:]


BROWSER_SCRIPT = r"""
// Lets the page's worker install, opens the page again and tells where each
// answer came from. Reads env (CACHE_URL, CACHE_EXE, CACHE_PROFILE) and
// prints "CACHE-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const context = await chromium.launchPersistentContext(process.env.CACHE_PROFILE ?? "", {
    executablePath: process.env.CACHE_EXE,
    viewport: { width: 1280, height: 900 },
  })
  const result: Record<string, unknown> = { ok: false }
  try {
    const page = await context.newPage()
    const url = process.env.CACHE_URL ?? ""
    // Each load of a document in the page; the app's own route changes in the page are no load.
    let navigations = 0
    page.on("request", (request: any) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) navigations += 1
    })
    await page.goto(url, { waitUntil: "load", timeout: 60000 })
    result.active = await page.evaluate(async () => {
      const active = (async () => {
        const registration = await navigator.serviceWorker.ready
        const worker = registration.active
        if (worker && worker.state !== "activated")
          await new Promise((done) => worker.addEventListener("statechange", () => worker.state === "activated" && done(null)))
        return registration.active?.state ?? ""
      })()
      // A worker that fails to install never gets ready: say so instead of waiting.
      return Promise.race([active, new Promise((done) => setTimeout(() => done("not active after 60 s"), 60000))])
    })
    if (result.active !== "activated") throw new Error(`the worker is ${result.active}`)
    // The first worker of a browser opens no page again.
    await page.waitForTimeout(3000)
    result.firstNavigations = navigations
    const assets: { url: string; worker: boolean }[] = []
    page.on("response", (response: any) => {
      const path = new URL(response.url()).pathname
      if (path.startsWith("/_assets/")) assets.push({ url: path, worker: response.fromServiceWorker() })
    })
    for (const open of [1, 2]) {
      const response = await page.goto(url, { waitUntil: "load", timeout: 60000 })
      result[`open${open}`] = {
        status: response?.status() ?? 0,
        fromWorker: response?.fromServiceWorker() ?? null,
        controlled: await page.evaluate(() => navigator.serviceWorker.controller !== null),
      }
    }
    result.assets = assets
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 2000)
  } finally {
    console.log("CACHE-RESULT " + JSON.stringify(result))
    await context.close()
  }
}

main()
"""


def test_live_each_open_of_the_page_asks_the_chat_server_for_the_start_page(tmp_path):
    from tests import books_standin
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    work = _browser_dir(tmp_path)
    (work / "cache.ts").write_text(BROWSER_SCRIPT, encoding="utf-8")
    mock, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 4)
    chat = chatdrive.Chat(
        chat_path=chat_path, books_url=books_standin.url(), books_token="made-up-token", books_today="2026-11-22",
        trial_dir=str(tmp_path / "trial"),
        settings=S.render(books_url=books_standin.url(), model="mock/mock-small", mock_url=mock_url), keep_keys=())
    try:
        chat.start()
        base = chat._base_url
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/sw.js", timeout=30) as response:
            worker = response.read().decode("utf-8", "replace")
        token = base64.b64encode(f"opencode:{chat._password}".encode()).decode()
        env = dict(os.environ, CACHE_EXE=_chromium_exe(), CACHE_PROFILE=str(tmp_path / "profile"),
                   CACHE_URL=f"{base}/?auth_token={urllib.parse.quote(token)}")
        r = subprocess.run([_resolve_bun(), "cache.ts"], cwd=work, capture_output=True, text=True, timeout=400,
                           env=env)
    finally:
        chat.stop()
        mock.shutdown()
        mock.server_close()
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("CACHE-RESULT "):] for line in out.splitlines() if line.startswith("CACHE-RESULT ")]
    assert found, out[-3000:]
    seen = json.loads(found[-1])
    assert seen["ok"], seen
    assert seen["active"] == "activated", seen
    assert seen["firstNavigations"] == 1, seen
    # The worker is there and controls the page, and still each open comes from the chat server.
    for open_ in ("open1", "open2"):
        assert seen[open_] == {"status": 200, "fromWorker": False, "controlled": True}, seen
    # The files with a fingerprint still come from the worker's cache.
    assert seen["assets"] and all(one["worker"] for one in seen["assets"]), seen["assets"][:20]
    # The worker's list holds only those files.
    assert 'url:"index.html"' not in worker and '"url":"index.html"' not in worker
    assert "_assets/" in worker


UPDATE_SCRIPT = r"""
// Opens the page in a browser profile that stays between runs. Reads env
// (UPDATE_URL, UPDATE_EXE, UPDATE_PROFILE, UPDATE_MODE, UPDATE_WANT) and
// prints "UPDATE-RESULT {...}". Mode "older": waits until the page's worker
// is active. Mode "open": waits up to 30 s until the page holds the scripts
// of UPDATE_WANT, and counts the page's navigations.
import { chromium } from "@playwright/test"

// The page's scripts, or null while the page is being opened again (a read then may not end: 2 s at most).
async function scripts(page: any): Promise<string[] | null> {
  const read = page
    .evaluate(() =>
      Array.from(document.querySelectorAll("script[src]")).map((s) => (s as HTMLScriptElement).getAttribute("src") ?? ""),
    )
    .catch(() => null)
  return Promise.race([read, new Promise<null>((done) => setTimeout(() => done(null), 2000))])
}

async function main() {
  const context = await chromium.launchPersistentContext(process.env.UPDATE_PROFILE ?? "", {
    executablePath: process.env.UPDATE_EXE,
    viewport: { width: 1280, height: 900 },
  })
  const result: Record<string, unknown> = { ok: false, stage: "start" }
  // A run that hangs still tells where it was.
  const watchdog = setTimeout(() => {
    console.log("UPDATE-RESULT " + JSON.stringify({ ...result, error: "no end after 150 s" }))
    process.exit(0)
  }, 150000)
  try {
    const page = await context.newPage()
    // Each load of a document in the page; the app's own route changes in the page are no load.
    let navigations = 0
    page.on("request", (request: any) => {
      if (request.isNavigationRequest() && request.frame() === page.mainFrame()) navigations += 1
    })
    const response = await page.goto(process.env.UPDATE_URL ?? "", { waitUntil: "load", timeout: 60000 })
    result.stage = "loaded"
    result.fromWorker = response?.fromServiceWorker() ?? null
    result.first = await scripts(page)
    result.stage = "read"
    if (process.env.UPDATE_MODE === "older") {
      result.active = await page.evaluate(async () => {
        const active = (async () => {
          const registration = await navigator.serviceWorker.ready
          const worker = registration.active
          if (worker && worker.state !== "activated")
            await new Promise((done) => worker.addEventListener("statechange", () => worker.state === "activated" && done(null)))
          return registration.active?.state ?? ""
        })()
        return Promise.race([active, new Promise((done) => setTimeout(() => done("not active after 60 s"), 60000))])
      })
      await page.waitForTimeout(2000)
    } else {
      const want = JSON.stringify(JSON.parse(process.env.UPDATE_WANT ?? "[]"))
      const until = Date.now() + 30000
      let now = await scripts(page)
      result.stage = "waiting"
      while (JSON.stringify(now) !== want && Date.now() < until) {
        await page.waitForTimeout(500)
        now = await scripts(page)
      }
      await page.waitForTimeout(2000)
      result.last = await scripts(page)
      // What the worker's caches hold besides the files with a fingerprint: no page.
      result.cachedPages = await page.evaluate(async () => {
        const found: string[] = []
        for (const name of await caches.keys())
          for (const request of await (await caches.open(name)).keys())
            if (!new URL(request.url).pathname.startsWith("/_assets/")) found.push(new URL(request.url).pathname)
        return found
      })
    }
    result.navigations = navigations
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 2000)
  } finally {
    clearTimeout(watchdog)
    console.log("UPDATE-RESULT " + JSON.stringify(result))
    await context.close()
  }
}

main()
"""


def _older_build(tmp_path: Path, request) -> str:
    """The chat program built from every patch before this one: its page worker answers an open from its cache. A
    later patch may change a file that this one adds, so the build stops before it."""
    bun = _resolve_bun()
    patches = [one for one in sorted(PATCHES.glob("*.patch"), key=lambda p: p.name) if one.name < PATCH.name]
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


def test_live_after_an_update_the_new_worker_opens_the_older_page_again(tmp_path, request, monkeypatch):
    from tests import books_standin
    from tests.support import chatdrive

    new_program = _resolve_chat_binary()
    if os.uname().sysname != "Linux" or os.uname().machine != "x86_64":
        pytest.skip("the older build is made for linux-x64")
    older_program = _older_build(tmp_path, request)
    work = _browser_dir(tmp_path)
    (work / "update.ts").write_text(UPDATE_SCRIPT, encoding="utf-8")
    # The same address for both builds: the browser keeps one worker per address.
    port = chatdrive._free_port()
    monkeypatch.setattr(chatdrive, "_free_port", lambda: port)
    mock, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 4)

    def open_page(program: str, mode: str, want: list[str] | None = None) -> tuple[dict, list[str]]:
        chat = chatdrive.Chat(
            chat_path=program, books_url=books_standin.url(), books_token="made-up-token",
            books_today="2026-11-22", trial_dir=str(tmp_path / "trial"),
            settings=S.render(books_url=books_standin.url(), model="mock/mock-small", mock_url=mock_url),
            keep_keys=())
        chat.start()
        try:
            served = _served_scripts(chat._base_url)
            token = base64.b64encode(f"opencode:{chat._password}".encode()).decode()
            env = dict(os.environ, UPDATE_EXE=_chromium_exe(), UPDATE_PROFILE=str(tmp_path / "profile"),
                       UPDATE_URL=f"{chat._base_url}/?auth_token={urllib.parse.quote(token)}", UPDATE_MODE=mode,
                       UPDATE_WANT=json.dumps(want or served))
            r = subprocess.run([_resolve_bun(), "update.ts"], cwd=work, capture_output=True, text=True,
                               timeout=300, env=env)
        finally:
            chat.stop()
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        found = [line[len("UPDATE-RESULT "):] for line in out.splitlines() if line.startswith("UPDATE-RESULT ")]
        assert found, out[-3000:]
        seen = json.loads(found[-1])
        assert seen["ok"], seen
        return seen, served

    try:
        older, older_scripts = open_page(older_program, "older")
        assert older["active"] == "activated", older
        first, new_scripts = open_page(new_program, "open")
        second, _ = open_page(new_program, "open")
    finally:
        mock.shutdown()
        mock.server_close()
    assert older["first"] == older_scripts and older_scripts != new_scripts, (older, new_scripts)
    # The first open after the update: the older worker still answers it with the older page (the chat server no
    # longer has that page), and then the new worker takes over and opens the page again, so it shows the new build.
    assert first["first"] == older_scripts, first
    assert first["last"] == new_scripts and first["navigations"] == 2 and first["cachedPages"] == [], first
    # The next open shows the new build at once, and is not opened again.
    assert second["first"] == new_scripts and second["navigations"] == 1 and second["cachedPages"] == [], second
