"""A model's data goes to the approved address only, also when the server there redirects.

The consent names a host and a port. The chat's HTTP client followed redirects, so a redirect from the approved
address carried the request (the words, the books' figures, and most provider keys) to an address the owner never
saw. Patch 43 follows no redirect of a model request, on the same host or another, and ends the turn with one plain
line. A guard reads every code file of the program and its web page: a send that is neither under the rule nor listed
with its reason in ``_chat_senders.py`` is red.

Static checks need nothing but the repo. The guard needs the pinned source. The patch's own ``bun`` suite needs the pinned source and its packages.
Live checks need ``ERPCLAW_CHAT_PATH`` (the built program) and made-up books; each assertion about what was sent
reads the requests that stand-in servers received.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

import _chat_senders as chat_senders  # noqa: E402
from _opencode_tree import make_tree  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import _Books, _resolve_chat_binary  # noqa: E402
from test_books_display import LIVE_TODAY, _resolve_bun  # noqa: E402
from test_books_ready import _failed_idles, _run  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "43-erpclaw-no-redirect.patch"
PATCH_BEFORE = "42-erpclaw-key-check.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

BUN_TEST = "packages/core/test/erpclaw-no-redirect.test.ts"
CONSOLE_TEST = "packages/core/test/plugin/provider-opencode.test.ts"
PATCH_FILES = {
    "packages/ai/src/route/executor.ts",
    "packages/core/src/aisdk.ts",
    "packages/core/src/effect/app-node-platform.ts",
    "packages/core/src/plugin/provider/chatgpt.ts",
    "packages/core/src/plugin/provider/github-copilot.ts",
    "packages/core/src/plugin/provider/gitlab.ts",
    "packages/core/src/plugin/provider/openai.ts",
    "packages/core/src/plugin/provider/xai.ts",
    "packages/core/src/session/runner/step.ts",
    "packages/core/src/session/to-session-error.ts",
    "packages/util/src/effect/app-node-platform.ts",
    "packages/core/src/plugin/provider/opencode.ts",
    BUN_TEST,
    CONSOLE_TEST,
}
BUN_PASSING = 71
# The pinned source's own redirect cases of the Console's web search and skill download.
CONSOLE_TEST_CASES = 5

REDIRECT_TYPE = "erpclaw.redirect"
LINE = ("Your model's address sends requests on to another address, so nothing more was sent. Put the right address "
        "in your chat settings. If its host or port changes, your books ask for your consent again before anything "
        "goes there.")


def _added_lines(patch: Path, name: str) -> str:
    out: list[str] = []
    inside = False
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_43_comes_after_patch_42_and_the_readme_names_it():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PATCH.name) > names.index(PATCH_BEFORE), names
    text = (PATCHES / "README.md").read_text(encoding="utf-8")
    line = next(one for one in text.splitlines() if PATCH.name in one)
    for words in ("no redirect", "same host", "key", LINE, "list of models", "never updates", "`sap-ai-core`",
                  "web search", "skill download still follows, to another origin too", "`location` header",
                  "`claude-agent`", "`gitlab-ai-provider`", "`address_unknown`", "GET or a HEAD"):
        assert words in line, words


def test_patch_changes_only_its_files():
    changed = {line.split(" ")[-1][2:] for line in PATCH.read_text(encoding="utf-8").splitlines()
               if line.startswith("diff --git ")}
    assert changed == PATCH_FILES, sorted(changed)


def test_the_readme_says_what_the_card_does_not_show():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    entry = next(one for one in readme.splitlines() if "**A consent names the address.**" in one)
    for words in ("sends your request on to another address", "nothing more is sent", "proxy",
                  "the card does not show it"):
        assert words in entry, words


# ---------------------------------------------------------------------------
# The patch's own bun suite, against stand-in servers
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def installed_tree(tmp_path_factory):
    """The patched source with its own packages: the suite imports the patched packages by name, so links to the
    source folder's installed packages would load the unpatched ones."""
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-redirect") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    for one in sorted(PATCHES.glob("*.patch"), key=lambda p: p.name):
        _run(["git", "-C", str(dst), "apply", str(one)])
    bun = _resolve_bun()
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=dst, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    return dst, bun, env


def test_bun_no_redirect_of_a_model_request_is_followed(installed_tree):
    """301, 302, 303, 307 and 308 to the same host and port, another port and another host: each provider standard,
    a request with its own fetch, an AI SDK package, a WebSocket upgrade, a plugin's request with a key, Copilot's
    title request and GitLab's list of models reach the approved address only; a list of models with no key and no
    books data follows as before."""
    tree, bun, env = installed_tree
    done = subprocess.run([bun, "test", "test/erpclaw-no-redirect.test.ts", "--timeout", "30000"],
                          cwd=tree / "packages" / "core", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-4000:]
    assert re.search(rf"\b{BUN_PASSING} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


def test_bun_a_console_web_search_is_not_sent_on_to_another_origin(installed_tree):
    """The Console's code follows redirects by hand. A web search carries the search words: after 301, 302, 303, 307
    and 308 another origin receives nothing, and within the Console's origin it still follows. A skill download, a GET
    with no body, still follows to another origin, without the sign-in."""
    tree, bun, env = installed_tree
    done = subprocess.run([bun, "test", "test/plugin/provider-opencode.test.ts", "-t", "redirect", "--timeout",
                           "30000"], cwd=tree / "packages" / "core", env=env, capture_output=True, text=True,
                          timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-4000:]
    assert re.search(rf"\b{CONSOLE_TEST_CASES} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


# ---------------------------------------------------------------------------
# The guard: every file of the chat source that can send
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def patched_source(tmp_path_factory):
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    return make_tree(tmp_path_factory.mktemp("opencode-senders") / "src", PIN, patches)


def test_every_place_of_the_chat_source_that_can_send_follows_no_redirect_or_is_listed(patched_source):
    """All code of the packages the program and its web page use, plugins among them: a plain fetch, a client library,
    a client of its own, a socket or a read of a redirect's ``location`` header is red unless it is in the list with its
    reason."""
    packages = set(chat_senders.runtime_packages(patched_source))
    assert {"@opencode/cli", "@opencode/core", "@opencode/ai", "@opencode/util", "@opencode/app",
            "@opencode/plugin-browser", "@opencode/gui-plugins"} <= packages, sorted(packages)
    sites, imported = chat_senders.read_tree(patched_source)
    found = chat_senders.differences(sites, imported)
    assert not found, "\n".join(found)
    assert chat_senders.foreign_subpaths(patched_source) == []


def test_only_the_loopback_call_of_a_provider_plugin_is_without_the_rule(patched_source):
    plugins = patched_source / "packages" / "core" / "src" / "plugin" / "provider"
    plain = []
    for path in sorted(plugins.rglob("*.ts")):
        source = path.read_text(encoding="utf-8")
        plain += [(path.name, source.splitlines()[line - 1].strip())
                  for kind, line in chat_senders.find_sites(source) if kind == "fetch"]
    assert plain == [("openai.ts", "fetch(`http://localhost:${port}/cancel`, {")], plain


@pytest.mark.parametrize("source, kind", [
    ('await fetch(url, { method: "POST", body })', "fetch"),
    ("await globalThis.fetch(url)", "fetch"),
    ('await fetch(url, { redirect: "manual", ...init })', "fetch"),
    ('await fetch(url, { headers: { redirect: "manual" } })', "fetch"),
    ('import { erpclawFetch as send } from "@opencode/util/erpclaw-outbound"', "value"),
    ('await fetch(url, { note: \'redirect: "manual"\' })', "fetch"),
    ('await fetch(url) // redirect: "manual"', "fetch"),
    ('const script = `fetch(TOKEN_URL,{method:"POST"})`', "fetch"),
    ('const text = `${await fetch(url)}`', "fetch"),
    ('await (input.fetch ?? fetch)(url, { method: "POST" })', "fetch"),
    ('discover({ fetch: (input, init) => fetch(input, { ...init }) })', "fetch"),
    ("const send = input.fetch ?? fetch", "value"),
    ("createClient({ baseURL, fetch: globalThis.fetch })", "value"),
    ("const send = yield* FetchHttpClient.Fetch", "value"),
    ("program.pipe(Effect.provide(FetchHttpClient.layer))", "client"),
    ('fetch(url, { redirect: "follow" })', "client"),
    ("new WebSocket(url)", "socket"),
    ('import { request } from "node:http"', "node-net"),
    ('const http = await import("node:https")', "node-net"),
    ('run(["curl", "-fsSL", url])', "program"),
    ("const next = response.headers.location", "location"),
    ('const next = response.headers.get("Location")', "location"),
    ('const next = answer.headers?.["location"]', "location"),
    ('const next = Headers.get(response.headers, "location")', "location"),
    ('const next = res.getHeader("location")', "location"),
    ("const { location } = response.headers", "location"),
    ('return new Response(null, { status: 302, headers: { location: "/waiting" } })', None),
    ("await import(name)", "by-name"),
    ("evt.sdk = factory({ deploymentId })", "sdk"),
    ("evt.sdk = { languageModel: (id) => new Model(id) }", "sdk"),
    ("evt.sdk = mod.createGitLab({\n  ...evt.options,\n  apiKey,\n})", None),
    ("evt.sdk = ((yield* load(npm)) as (options: any) => any)(evt.options)", None),
    ('await fetch(url, { ...init, signal, redirect: "manual" })', None),
    ('await fetch(url, {\n  redirect: "error",\n  body: JSON.stringify({ ...rest }),\n})', None),
    ("// fetch(url)\n/* new WebSocket(url) */", None),
    ('const tool = "fetch"', None),
    ('import { createServer } from "node:http"', None),
    ("fetch(request) { return new Response() },", None),
])
def test_the_guard_sees_each_way_of_sending(source, kind):
    found = {one for one, _line in chat_senders.find_sites(source)}
    assert (kind in found) if kind else not found, (source, found)


def test_the_guard_sees_a_client_library(tmp_path):
    for source in ('import axios from "axios"', 'const { got } = await import("got")', 'require("node-fetch")'):
        found = chat_senders.find_imports(source, set())
        assert len(found) == 1 and not found & chat_senders.QUIET and not found & set(chat_senders.LIBRARIES), source
        assert chat_senders.differences({}, {one: {"packages/core/src/x.ts"} for one in found})
    assert chat_senders.find_imports('import type { Got } from "got"', set()) == set()
    # A listed library in a file it is not listed for is red as well.
    name = "gitlab-ai-provider"
    listed = set(chat_senders.LIBRARIES[name][0]) | {"packages/core/src/x.ts"}
    assert any(name in one for one in chat_senders.differences({}, {name: listed}))


# ---------------------------------------------------------------------------
# Live: the built chat program, books that need no consent, a model address that redirects
# ---------------------------------------------------------------------------

STATUSES = (301, 302, 303, 307, 308)
KEY = "made-up-provider-key"
ASKED = "How much do our customers owe us, case"


class _Recording(BaseHTTPRequestHandler):
    """Records each request. The approved server answers it with the redirect the test asks for."""

    def _any(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        entry = {"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                 "body": self.rfile.read(length).decode("utf-8", "replace")}
        redirect = self.server.redirect
        if redirect is not None and self.path != "/elsewhere":
            self.server.received.append(entry)
            status, location = redirect
            self.send_response(status)
            self.send_header("Location", location)
        else:
            self.server.elsewhere.append(entry)
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = do_PUT = _any

    def log_message(self, *args) -> None:
        pass


def _server() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Recording)
    server.redirect, server.received, server.elsewhere = None, [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# Each route: its model, and the settings that point its provider at the stand-in.
ROUTES = {
    "openai-compatible": ("mock/mock-small", None),
    "anthropic": ("anthropic/claude-haiku-5-5", "anthropic"),
    # This provider opens a WebSocket first and falls back to HTTP.
    "openai": ("openai/gpt-5.4-mini", "openai"),
    "ollama-local": ("ollama-local/gpt-oss:20b", "ollama-local"),
}


@pytest.mark.parametrize("route", list(ROUTES))
def test_live_a_redirecting_model_address_gets_the_one_request_and_nothing_goes_on(tmp_path, route):
    """Five redirects, each to the same server and to another host: the address they name receives nothing, the step
    is sent once and not tried again, the turn ends with the plain line, and a new conversation's title goes no
    further either."""
    from tests.support import chatcheck, chatdrive

    chat_path = _resolve_chat_binary()
    model, provider = ROUTES[route]
    books = _Books("redirect")
    server_proc = chat = None
    approved, other = _server(), _server()
    try:
        runtime_url = books.setup()
        state_dir = tmp_path / "books-state"
        state_dir.mkdir()
        env = dict(os.environ)
        env.update(ERPCLAW_DATABASE_URL=runtime_url, ERPCLAW_BOOKS_STATE_DIR=str(state_dir),
                   ERPCLAW_MAIL_DIR=str(tmp_path), TZ="UTC")
        for name in ("ERPCLAW_TODAY", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_TOKEN",
                     "ERPCLAW_ALLOW_OWNER_RUNTIME"):
            env.pop(name, None)
        server_proc, _drain, public_url = chatcheck.start_books_server(env)
        base = f"http://127.0.0.1:{approved.server_port}"
        config = S.render(books_url=public_url, model=model, mock_url=base)
        # The title is a model request too: keep the chat program's own title agent.
        del config["agents"]["title"]
        if provider is not None:
            block = config["providers"].setdefault(provider, {})
            settings = block.setdefault("settings", {})
            settings["baseURL"] = f"{base}/v1"
            if provider != "ollama-local":
                settings["apiKey"] = KEY
        chat = chatdrive.Chat(chat_path=chat_path, books_url=public_url, books_token=books.token,
                              books_today=LIVE_TODAY, trial_dir=str(tmp_path / "trial"), settings=config,
                              keep_keys=())
        chat.start()
        provider_id, model_id = model.split("/", 1)
        sid = chat.session("owner", {"providerID": provider_id, "id": model_id})
        case = 0
        for status in STATUSES:
            for location in (f"{base}/elsewhere", f"http://localhost:{other.server_port}/elsewhere"):
                case += 1
                approved.redirect = (status, location)
                body = {"text": f"{ASKED} {case}?", "delivery": "steer",
                        "metadata": {"agent": "erpclaw",
                                     "model": {"providerID": provider_id, "modelID": model_id}}}
                sent_before = len(approved.received)
                code, data = chat._request("POST", f"/api/session/{sid}/prompt", body=body, timeout=60, sid=sid)
                assert code in (200, 201, 202, 204), (code, data)
                assert chat.wait_idle(sid, 90), f"{status} to {location}: the turn did not end"
                assert approved.elsewhere == [] and other.elsewhere == [], (status, location)
                failed = _failed_idles(chat.raw_messages(sid))
                assert len(failed) == case, (status, location, failed)
                assert (failed[-1]["error"]["type"], failed[-1]["error"]["message"]) == (REDIRECT_TYPE, LINE)
                new = [one for one in approved.received[sent_before:] if one["method"] == "POST"]
                steps = [one for one in new if json.loads(one["body"]).get("tools")]
                assert len(steps) == 1, (status, location, len(steps), len(new))
        if provider_id != "ollama-local":
            posts = [json.loads(one["body"]) for one in approved.received if one["method"] == "POST"]
            assert any(not one.get("tools") for one in posts), "no title request was made"
    finally:
        if chat is not None:
            chat.stop()
        if server_proc is not None:
            chatcheck.stop_process(server_proc)
        for one in (approved, other):
            one.shutdown()
            one.server_close()
        books.close()
