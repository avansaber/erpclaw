"""The first New session on a fresh chat server names the one agent.

A fresh server answers its first agent list with the built-in agents only
(Build first) until its configured agents are ready, about 0.4 to 2.6 s.
A New session sent inside that window used to carry agent ``build`` and the
server's agent check refused it: the refusal is right, but the person meets
a refused first send. The fix is in the web app (patch 30): the default
agent is the chat's one agent when the list holds it, and the composer
holds a send while the list holds built-ins only, for at most
``FIRST_AGENT_WAIT_MS``, then sends with that agent or, at the bound, as
before. The agent check itself does not change: a body naming any other
agent is still refused.

The bun cases run on a copy of the pinned source with every patch applied
and skip without it. The live case needs ``ERPCLAW_CHAT_PATH`` (the built
program); it rewrites the page's first agent list answer without the
chat's agent, so the send is inside the window for certain (later answers
pass through, as the page re-reads the list), and reads the create call
the page made.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_allow_list import (  # noqa: E402
    PIN,
    PATCHES,
    SERVER_TEST,
    _World,
    _bun_test,
    _chromium_exe,
    _resolve_bun,
    _resolve_chat_binary,
    _run,
)
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCH30 = PATCHES / "30-erpclaw-first-session-agent.patch"
FIRST_AGENT_FILE = "packages/app/src/providers/models/erpclaw-first-agent.ts"
FIRST_AGENT_TEST = "src/providers/models/erpclaw-first-agent.test.ts"
AGENT_FILE = "packages/app/src/providers/models/agent.ts"
SESSION_SELECTION = "packages/app/src/providers/models/selection.tsx"
COMPOSER_SELECTION = "packages/app/src/composer/selection.ts"
SUBMIT_FILE = "packages/app/src/composer/submit.ts"
LINE_PREFIX = "erpclaw allow list: refused "


def _added_text(name: str) -> str:
    out: list[str] = []
    inside = False
    for line in PATCH30.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
            continue
        if inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _refusal_lines(world) -> list[str]:
    return [line for line in world.chat._drain.text().splitlines() if line.startswith(LINE_PREFIX)]


def _settled_refusals(world) -> list[str]:
    time.sleep(0.5)
    return _refusal_lines(world)


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    bun = _resolve_bun()
    dst = tmp_path_factory.mktemp("opencode-first-agent") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    for patch in sorted(PATCHES.glob("*.patch"), key=lambda p: p.name):
        _run(["git", "-C", str(dst), "apply", str(patch)])
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    r = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=dst, env=env,
                       capture_output=True, text=True, timeout=1200)
    assert r.returncode == 0, f"bun install failed: {r.stderr[-2000:]}"
    return dst, bun, env


# ---------------------------------------------------------------------------
# bun: the hold, and the agent check that stays
# ---------------------------------------------------------------------------

def test_bun_the_composer_holds_the_send_until_erpclaw_lists(patched_tree):
    """While the list holds built-ins only there is no first agent, so the
    composer holds the send; once the chat's agent is listed the send names
    it. The hold is bounded by one wait value."""
    dst, bun, env = patched_tree
    helper = (dst / FIRST_AGENT_FILE).read_text(encoding="utf-8")
    assert "export const ERPCLAW_FIRST_AGENT = \"erpclaw\"" in helper
    assert "export function hasFirstAgent" in helper
    assert "export function firstAgentName" in helper
    code, out = _bun_test(patched_tree, "packages/app", FIRST_AGENT_TEST)
    assert code == 0, out[-4000:]
    assert re.search(r"\b0 fail\b", out), out[-3000:]
    # The default agent prefers the chat's agent, and the composer's loading
    # and send selection hold while it is missing from the list.
    assert "ERPCLAW_FIRST_AGENT" in _added_text(AGENT_FILE)
    assert "firstAgentName" in _added_text(SESSION_SELECTION)
    assert "hasFirstAgent" in _added_text(COMPOSER_SELECTION)
    assert "hasFirstAgent" in _added_text(SUBMIT_FILE)
    assert "FIRST_AGENT_WAIT_MS" in _added_text(SUBMIT_FILE)


def test_bun_another_agent_is_still_refused(patched_tree):
    """Guard: a body naming agent ``build`` is still refused with check
    ``agent``. The wait is the fix, not a wider check."""
    dst, bun, env = patched_tree
    code, out = _bun_test(patched_tree, "packages/server", SERVER_TEST)
    assert code == 0, out[-4000:]
    assert "POST /api/session" in out or "0 fail" in out, out[-3000:]
    listing = _added_text("packages/server/src/erpclaw-allow-list.ts") if PATCH30.is_file() else ""
    assert "ERPCLAW_AGENT" not in listing


# ---------------------------------------------------------------------------
# Live: the first New session on a fresh server
# ---------------------------------------------------------------------------

WEB_SCRIPT = r"""
// The web app on a fresh server, its first agent list answer rewritten
// without the chat's agent: the list the page holds first is the built-ins
// only, as on a server whose configured agents are not ready yet, and
// later answers pass through unchanged. The script opens New session,
// types and presses Enter without waiting for the composer's model
// control, and records every chat call, the agent of each body that names
// one, and how long the create took after Enter.
// Prints "FIRST-AGENT-RESULT {...}".
import { chromium } from "@playwright/test"

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.FIRST_EXE })
  const result: Record<string, unknown> = { ok: false }
  const calls: string[] = []
  const bodies: unknown[] = []
  const pageerrors: string[] = []
  let heldMs = -1
  Object.assign(result, { calls, bodies, pageerrors })
  try {
    const page = await (await browser.newContext({ serviceWorkers: "block", viewport: { width: 1400, height: 900 } })).newPage()
    const home = process.env.FIRST_URL ?? ""
    const origin = new URL(home).origin
    const route = (url: URL) => url.pathname.replace(/ses_[A-Za-z0-9]+/g, ":id")
    let agentCalls = 0
    await page.route("**/api/agent**", async (req: any) => {
      agentCalls++
      const res = await req.fetch()
      const text = await res.text()
      if (agentCalls === 1) {
        const json = JSON.parse(text)
        const rows = (json.data ?? json).filter((item: any) => (item.id ?? item.name) !== "erpclaw")
        await req.fulfill({ response: res, body: JSON.stringify({ ...json, data: rows }) })
      } else {
        await req.fulfill({ response: res, body: text })
      }
    })
    page.on("request", (req: any) => {
      const url = new URL(req.url())
      if (url.origin !== origin || !url.pathname.startsWith("/api/") || req.method() === "GET") return
      let body: any
      try { body = JSON.parse(req.postData() ?? "") } catch { return }
      if (body && typeof body === "object" && "agent" in body) bodies.push({ route: `${req.method()} ${route(url)}`, agent: body.agent })
    })
    page.on("response", (res: any) => {
      const url = new URL(res.url())
      if (url.origin === origin && url.pathname.startsWith("/api/")) calls.push(`${res.status()} ${res.request().method()} ${route(url)}`)
    })
    page.on("pageerror", (error: any) => pageerrors.push(String(error).slice(0, 300)))
    const info = page.waitForResponse((res: any) => {
      const url = new URL(res.url())
      return url.origin === origin && url.pathname === "/api/info" && res.status() === 200
    }, { timeout: 60000 })
    await page.goto(home, { waitUntil: "domcontentloaded", timeout: 60000 })
    await info
    await page.locator('button[aria-label="New session"]').first().click({ timeout: 60000 })
    await page.waitForURL(/\/new-session/, { timeout: 30000 })
    const composer = page.locator('[contenteditable="true"]').first()
    await composer.waitFor({ timeout: 60000 })
    const created = page.waitForResponse((res: any) => {
      const url = new URL(res.url())
      return url.origin === origin && url.pathname === "/api/session" && res.request().method() === "POST"
    }, { timeout: 60000 })
    const started = Date.now()
    await composer.click()
    await page.keyboard.type("List my items.")
    await page.keyboard.press("Enter")
    await created
    heldMs = Date.now() - started
    result.agentCallsAtCreate = agentCalls
    result.ok = true
  } catch (error: any) {
    result.error = String(error?.stack ?? error).slice(0, 2000)
  } finally {
    console.log("FIRST-AGENT-RESULT " + JSON.stringify({ ...result, heldMs }))
    await browser.close()
  }
}

main()
"""


def _chrome_exe() -> str:
    """The installed Chromium: the newest ``chromium-*`` build under the
    Playwright cache, else the shared helper's builds."""
    cache = Path.home() / ".cache" / "ms-playwright"
    found = sorted(cache.glob("chromium-*/chrome-linux64/chrome")) if cache.is_dir() else []
    if found:
        return str(found[-1])
    return _chromium_exe()


def test_live_the_first_new_session_names_erpclaw(tmp_path):
    """Live browser run on a fresh server: the first New session is sent
    while the page's list holds built-ins only. The send waits for the
    chat's agent (a later list answer carries it), the create body names
    agent ``erpclaw`` and the server admits it (no 403, no refusal line)."""
    exe = _chrome_exe()
    src = _resolve_source_dir()
    mods = src / "packages" / "app" / "node_modules"
    if not (mods / "@playwright" / "test" / "package.json").is_file():
        pytest.skip("opencode source folder has no installed @playwright/test")
    _resolve_chat_binary()
    world = _World(tmp_path)
    try:
        work = tmp_path / "first-agent-browser"
        work.mkdir()
        (work / "node_modules").symlink_to(mods)
        (work / "web.ts").write_text(WEB_SCRIPT, encoding="utf-8")
        token = base64.b64encode(f"opencode:{world.password}".encode()).decode()
        env = dict(os.environ, FIRST_EXE=exe,
                   FIRST_URL=f"{world.base}/?auth_token={urllib.parse.quote(token)}")
        r = subprocess.run([_resolve_bun(), "web.ts"], cwd=work, capture_output=True, text=True,
                           timeout=600, env=env)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        found = [line[len("FIRST-AGENT-RESULT "):] for line in out.splitlines()
                 if line.startswith("FIRST-AGENT-RESULT ")]
        assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
        data = json.loads(found[-1])
        assert data.get("ok"), json.dumps({**data, "refused": _refusal_lines(world)})[:6000]
        assert data["pageerrors"] == [], data["pageerrors"]
        creates = [call for call in data["calls"] if call.endswith(" POST /api/session")]
        assert creates == ["200 POST /api/session"], data["calls"]
        agents = [body["agent"] for body in data["bodies"] if body["route"] == "POST /api/session"]
        assert agents == ["erpclaw"], data["bodies"]
        assert [call for call in data["calls"] if int(call.split(" ", 1)[0]) >= 400] == [], data["calls"]
        # The first read of the agents hides erpclaw, so a session created with erpclaw waited for the second read
        # (the time it waited depends on when the page read the agents, so it is not pinned).
        assert data["agentCallsAtCreate"] >= 2, data
        assert _settled_refusals(world) == []
    finally:
        world.close()
