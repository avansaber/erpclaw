"""Credential checks at composer submission, draft storage, prompt admission and provider transport.

The Bun scenarios apply the chat patches to the pinned source. They submit through the browser and mini composers,
admit a prompt and retry, and send a replay through the OpenAI Chat adapter with an in-memory HTTP provider.
The live scenarios drive the built browser and full-screen chat. The browser upload test checks CSV and PDF bytes under different names and media types.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from erpclaw_core import credentials

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import (  # noqa: E402
    PIN, bun_environment, bun_running_test, make_tree, passed_test_names, remove_tree, source_dir,
)
from tests.support.work_wait import run_with_outer_limit  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = next(iter(sorted(PATCHES.glob("*-erpclaw-key-check.patch"))), PATCHES / "missing-key-check.patch")
PHOTO_ONCE_PATCH = "39-erpclaw-receipt-photo-once.patch"
README = PATCHES / "README.md"
SHAPES_MODULE = "packages/util/src/erpclaw-key-check.ts"
FILES = [
    "packages/ai/src/route/client.ts",
    "packages/ai/src/route/executor.ts",
    "packages/app/src/composer/attachments/attachments.ts",
    "packages/app/src/composer/attachments/destination.ts",
    "packages/app/src/composer/erpclaw-key-check.test.ts",
    "packages/app/src/composer/erpclaw-key-check.ts",
    "packages/app/src/composer/erpclaw-receipt-photo.ts",
    "packages/app/src/composer/state.ts",
    "packages/app/src/composer/submit.ts",
    "packages/app/src/runtime/persistence/drafts.ts",
    "packages/app/src/runtime/server/api.ts",
    "packages/app/src/runtime/server/client.tsx",
    "packages/app/src/session/composer/controller.ts",
    "packages/app/src/session/composer/erpclaw-queue-edit.test.ts",
    "packages/app/src/session/composer/queue-machine.ts",
    "packages/core/src/session/to-session-error.ts",
    "packages/app/src/session/composer/queue.ts",
    "packages/app/src/session/requests/books-card.ts",
    "packages/app/src/workspaces/files/artifact.ts",
    "packages/app/tsconfig.json",
    "packages/cli/src/commands/handlers/api.ts",
    "packages/cli/src/commands/handlers/session/import.ts",
    "packages/cli/src/index.ts",
    "packages/cli/src/run/run.ts",
    "packages/cli/src/session-target.ts",
    "packages/cli/test/mini.test.ts",
    "packages/client/src/effect/generated/client.ts",
    "packages/client/src/mcp.ts",
    "packages/client/src/promise/generated/client.ts",
    "packages/client/src/service-probe.ts",
    "packages/client/src/solid/data.ts",
    "packages/client/src/solid/pty.ts",
    "packages/client/test/effect.test.ts",
    "packages/client/test/promise.test.ts",
    "packages/client/test/solid-data.test.ts",
    "packages/core/src/session.ts",
    "packages/core/src/session/compaction.ts",
    "packages/core/src/session/erpclaw-key-check.ts",
    "packages/core/src/session/error.ts",
    "packages/core/src/session/model-request.ts",
    "packages/core/src/session/model-transport.ts",
    "packages/core/src/session/request-id.ts",
    "packages/core/src/session/session.ts",
    "packages/core/src/session/title.ts",
    "packages/core/test/session-model-request-hooks.test.ts",
    "packages/core/test/session-model-transport.test.ts",
    "packages/core/test/session-prompt.test.ts",
    "packages/gui-plugins/src/terminal/terminal.tsx",
    "packages/gui-plugins/src/wsl/sidecar.ts",
    "packages/server/src/handlers/session.ts",
    "packages/server/src/middleware/schema-error.ts",
    "packages/tui/src/component/prompt/index.tsx",
    "packages/tui/src/component/terminal-pane.tsx",
    "packages/tui/src/context/client-mcp.tsx",
    "packages/tui/src/mini/footer.prompt.tsx",
    "packages/tui/test/app-lifecycle.test.tsx",
    "packages/tui/test/erpclaw-no-photo.test.tsx",
    "packages/tui/test/erpclaw-wait.test.tsx",
    "packages/tui/test/fixture/erpclaw-wait.ts",
    "packages/tui/test/mini/footer.view.test.tsx",
    SHAPES_MODULE,
    "packages/util/src/erpclaw-outbound.ts",
    "packages/util/test/erpclaw-key-check.test.ts",
]
LINE = "This message holds something shaped like {kind}, so nothing was sent. Take it out and send again."
ALNUM = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789"


def _stripe_key() -> str:
    return "sk_live_" + "".join(secrets.choice(ALNUM) for _ in range(24))


def _added(name: str | None = None) -> str:
    """The added lines of the patch, or of one file in it."""
    out: list[str] = []
    inside = name is None
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = name is None or line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def test_the_key_check_patch_is_one_purpose_with_its_readme_line():
    """The patch follows the photo patches and documents the checks at the draft and request boundaries."""
    assert PATCH.is_file(), "the key check patch is missing"
    files = [line.split(" b/", 1)[1] for line in PATCH.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    assert sorted(files) == sorted(FILES), files
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(PHOTO_ONCE_PATCH) < names.index(PATCH.name), names
    readme = README.read_text(encoding="utf-8")
    assert readme.index(PHOTO_ONCE_PATCH) < readme.index(PATCH.name)
    line = next(one for one in readme.splitlines() if one.startswith(f"- {PATCH.name}:"))
    for words in (LINE.format(kind="a Stripe key"),
                  "A photo or PDF you attach may be sent without this check.", "no way to send it anyway"):
        assert words in line, words
    assert "we check the contents of other files you attach" not in line.lower()
    for place in ("queued browser edit", "file names at upload", "client IDs", "final OpenAI Chat request bytes"):
        assert place in line, place
    # The composers and the server import the same shapes.
    assert 'from "../../../util/src/erpclaw-key-check"' in _added("packages/app/src/composer/erpclaw-key-check.ts")
    assert 'from "../../../util/src/erpclaw-key-check"' in _added("packages/core/src/session/session.ts")
    assert 'from "../../../../util/src/erpclaw-key-check"' in _added("packages/tui/src/component/prompt/index.tsx")
    assert "if (keyLine !== undefined) return yield* new KeyRefusedError({ message: keyLine })" in _added(
        "packages/core/src/session/session.ts")
    assert 'Effect.catchTag("Session.KeyRefusedError"' in _added("packages/server/src/handlers/session.ts")


def _javascript_pattern(pattern: str, flags: int) -> str:
    """Translate the books' whitespace and case-insensitive ASCII literals into Unicode JS regex syntax."""
    assert flags in (0, re.IGNORECASE)
    # ECMAScript /iu folds the Kelvin sign and long S. Python also folds dotted and dotless I.
    if flags & re.IGNORECASE:
        pattern = pattern.replace("i", "[iİı]").replace("A-Za-z", "A-Za-zİı")
    # Python includes four extra control separators in addition to Unicode White_Space.
    space = r"\p{White_Space}\u001c-\u001f"
    return (pattern.replace(r"[^\s", "[^" + space).replace(r"\s", "[" + space + "]")
            .replace(r"\S", "[^" + space + "]"))


def _chat_shape_table() -> str:
    """Generate the TypeScript definitions from the typed and strict patterns in credentials.py."""
    lines = ["export const ERPCLAW_KEY_SHAPES = ["]
    for label, words, pattern, flags in credentials.TYPED_SHAPES:
        lines.extend(["  {", f'    label: "{label}",', f'    words: "{words}",',
                      f"    source: String.raw`{_javascript_pattern(pattern, flags)}`,",
                      f'    flags: "{"i" if flags & re.IGNORECASE else ""}",', "  },"])
    _, _, strict, flags = credentials.NAME_RULE
    strict_flags = "iu" if flags & re.IGNORECASE else "u"
    return "\n".join([*lines, "] as const", "",
                      f'const strictAssignment = new RegExp(String.raw`{_javascript_pattern(strict, flags)}`, "{strict_flags}")'])


def test_the_chat_and_the_engine_hold_the_same_shapes():
    module = _added(SHAPES_MODULE)
    assert _chat_shape_table() == module[module.index("export const ERPCLAW_KEY_SHAPES"):module.index("\n\nconst PATTERNS")]
    assert 'new RegExp(shape.source, shape.flags + "u")' in module
    assert "return `" + LINE.replace("{kind}", "${kind}") + "`" in module
    assert f'ERPCLAW_CREDENTIAL_WITHHELD = "{credentials.WITHHELD}"' in module

    token = secrets.token_hex(12)
    cases = ["Bearer" + chr(c) + token for c in (9, 28, 31, 32, 133, 160, 0x2028, 0x2029, 0xfeff)]
    cases += ["clİent_secret=" + token, "apı_key=" + token, "ıBearer " + token, "ſecret=" + token]
    expected = [credentials.kind(label) if (label := credentials.check_typed(case)) else None for case in cases]
    run = subprocess.run([_bun(), "run", "-"], cwd=source_dir() / Path(SHAPES_MODULE).parent, input=module + "\nconsole.log(JSON.stringify(" +
                         json.dumps(cases) + ".map(erpclawKeyKind)))", capture_output=True, text=True, check=True)
    assert json.loads(run.stdout) == expected


# ---------------------------------------------------------------------------
# The patch's own bun suites, in a copy of the pinned source with every patch applied
# ---------------------------------------------------------------------------

# The one limit of a bun run of a test file, in seconds.
OUTER_LIMIT_S = 1800


def _bun() -> str:
    for cand in (os.environ.get("BUN"), str(Path.home() / ".bun" / "bin" / "bun"), "bun"):
        if cand and (Path(cand).is_file() or cand == "bun"):
            return cand
    pytest.skip("bun is missing")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    assert PATCH.is_file(), "the key check patch is missing"
    src = source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    dst = tmp_path_factory.mktemp("opencode-key-check") / "src"
    make_tree(dst, PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    # The core tests exercise the adapter and HTTP executor from this patched checkout.
    # Resolve workspace packages to this checkout so the TUI uses the patched client transport.
    for modules in [src / "node_modules", *(src / "packages").glob("*/node_modules")]:
        local = dst / modules.relative_to(src)
        local.mkdir(parents=True, exist_ok=True)
        for dep in modules.iterdir():
            if dep.name == "@opencode":
                (local / dep.name).mkdir()
                for scoped in dep.iterdir():
                    package = dst / "packages" / scoped.name
                    (local / dep.name / scoped.name).symlink_to(package if package.is_dir() else scoped)
            else:
                (local / dep.name).symlink_to(dep)
    yield dst
    remove_tree(dst)


def _run(tree: Path, package: str, argv: list[str]) -> str:
    """One bun run in a package of the tree: its console text, then one "(pass) name" line for each test that
    passed, read from the junit report (a second source beside the console).
    Bun's own limit for one test is off (its five seconds are wall-clock time for processor work, and the app's cold
    start falls in the first test); the run has one outer limit, and the failure at the limit names the test that
    was running."""
    cwd = tree / "packages" / package
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.xml"
        command = [_bun(), "test", "--timeout", "0", "--reporter=junit", f"--reporter-outfile={report}", *argv]
        r = run_with_outer_limit(command, cwd, bun_environment(), OUTER_LIMIT_S,
                                 lambda output: bun_running_test(output, argv, cwd))
        passed = passed_test_names(report) if report.is_file() else []
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert re.search(r"\b0 fail\b", out), out[-3000:]
    return out + "".join(f"\n(pass) {name}" for name in passed)


def test_the_shapes_name_each_kind_and_ordinary_words_pass(tree):
    _run(tree, "util", ["./test/erpclaw-key-check.test.ts"])


def test_a_typed_key_stays_in_the_composer_and_nothing_is_sent(tree):
    out = _run(tree, "app", ["--conditions=browser", "--isolate", "--preload", "./happydom.ts", "--preload",
                             "./src/session/requests/books-inbox-tsx-preload.ts",
                             "./src/composer/erpclaw-key-check.test.ts"])
    assert "(pass) the composer checks upload names and only skips PDF contents for PDF media" in out
    assert "(pass) photo and PDF contents can carry a key through the chat page after consent" in out
    assert re.search(r"\b7 pass\b", out), out[-2000:]


def test_the_server_refuses_a_key_before_it_is_stored(tree):
    out = _run(tree, "core", ["./test/session-prompt.test.ts"])
    assert "(pass) refuses a message that holds something shaped like a key before it is stored" in out


def test_a_queued_browser_edit_checks_the_draft_and_asks_before_sending_a_pdf(tree):
    _run(tree, "app", ["--conditions=browser", "--isolate", "--preload", "./happydom.ts", "--preload",
                       "./src/session/requests/books-inbox-tsx-preload.ts",
                       "./src/session/composer/erpclaw-queue-edit.test.ts"])


def test_retrying_an_acknowledged_prompt_keeps_one_browser_row(tree):
    out = _run(tree, "client", ["--conditions=browser", "./test/solid-data.test.ts", "-t",
                                "retrying the acknowledged|reports optimistic sessions as creating"])
    assert re.search(r"\b2 pass\b", out), out[-2000:]


def test_run_attachment_errors_use_the_position_and_omit_the_name(tree):
    _run(tree, "cli", ["./test/mini.test.ts", "-t", "identifies an attachment by position"])


def test_resumed_model_requests_withhold_stored_keys(tree):
    out = _run(tree, "core", ["./test/session-model-request-hooks.test.ts", "-t", "withholds keys from resumed"])
    assert re.search(r"\b1 pass\b", out), out[-2000:]


def test_adapter_refuses_joined_text_and_a_tool_pdf_filename_before_transport(tree):
    out = _run(tree, "core", ["./test/session-model-request-hooks.test.ts", "-t", "refuses the adapter body"])
    assert re.search(r"\b8 pass\b", out), out[-2000:]
    out = _run(tree, "core", ["./test/session-model-transport.test.ts", "-t", "credential in the outgoing WebSocket frame"])
    assert re.search(r"\b1 pass\b", out), out[-2000:]


def test_autocomplete_with_a_typed_key_sends_no_file_search(tree):
    for suite, name in [("promise", "before fetch"), ("effect", "before HTTP dispatch")]:
        out = _run(tree, "client", [f"./test/{suite}.test.ts", "-t", name])
        assert re.search(r"\b2 pass\b", out), out[-2000:]
    out = _run(tree, "tui", ["./test/app-lifecycle.test.tsx", "-t", "a key in mention autocomplete"])
    assert re.search(r"\b1 pass\b", out), out[-2000:]


def test_the_mini_composer_checks_before_queueing_or_history(tree):
    out = _run(tree, "tui", ["./test/mini/footer.view.test.tsx", "-t", "mini keeps a key"])
    assert re.search(r"\b1 pass\b", out), out[-2000:]


def test_the_page_tests_wait_by_time_not_by_passes(tree):
    """The page tests of the full-screen and mini composers wait for a frame by time: draw, look, sleep 25 ms, again, to
    a wall limit of 120 s. The renderer's own wait counts 20 passes and stops when nothing is scheduled, so on a loaded
    machine it gave up while an answer was on its way. No test gets a longer fixed sleep."""
    helper = _added("packages/tui/test/fixture/erpclaw-wait.ts")
    assert "export const ERPCLAW_WAIT_LIMIT_MS = 120_000" in helper
    assert "const ERPCLAW_WAIT_STEP_MS = 25" in helper
    assert "await setup.renderOnce()" in helper and "setup.captureCharFrame()" in helper
    out = _run(tree, "tui", ["./test/erpclaw-wait.test.tsx"])
    assert re.search(r"\b1 pass\b", out), out[-2000:]
    # The key tests of both composers, and the photo suite of the full-screen chat, use it for every wait.
    tests = tree / "packages" / "tui" / "test"
    lifecycle = (tests / "app-lifecycle.test.tsx").read_text(encoding="utf-8")
    key_test = lifecycle[lifecycle.index('test("a key in mention autocomplete'):]
    mini = (tests / "mini" / "footer.view.test.tsx").read_text(encoding="utf-8")
    mini_test = mini[mini.index('test("mini keeps a key'):]
    photos = (tests / "erpclaw-no-photo.test.tsx").read_text(encoding="utf-8")
    for name, text in (("lifecycle", key_test), ("mini", mini_test), ("photos", photos)):
        assert "erpclawWaitForFrame(" in text, name
        assert not re.search(r"\.waitFor(Frame)?\(", text), name
        assert "Bun.sleep" not in text and not re.search(r"setTimeout\([^)]*, *[0-9]{3,}", text), name


BROWSER_DRAFT = """
import assert from "node:assert/strict"
import { chromium, expect } from "@playwright/test"

const key = process.env.DRAFT_SAMPLE!
const text = `Connect payments with ${key}`
const browser = await chromium.launch({ executablePath: process.env.DRAFT_CHROMIUM })
try {
  const context = await browser.newContext({ serviceWorkers: "block" })
  await context.addCookies(JSON.parse(process.env.DRAFT_COOKIES!))
  const page = await context.newPage()
  let postedKey = false
  page.on("request", (request) => { postedKey ||= request.postData()?.includes(key) ?? false })
  await page.addInitScript(({ key }) => {
    const original = IDBObjectStore.prototype.put
    const writes = { count: 0, key: false, clean: false }
    Object.assign(window, { draftWrites: writes })
    IDBObjectStore.prototype.put = function(value: unknown, ...args: [IDBValidKey?]) {
      if (this.name === "documents" && typeof value === "string") {
        writes.count++
        writes.key ||= value.includes(key)
        writes.clean ||= value.includes("Connect payments draft")
      }
      return original.call(this, value, ...args)
    }
  }, { key })
  await page.goto(process.env.DRAFT_URL!, { waitUntil: "domcontentloaded" })
  const composer = page.locator('[contenteditable="true"]').first()
  await composer.fill("Connect payments draft", { timeout: 60000 })
  await page.waitForFunction(() => window.draftWrites.clean)
  const before = await page.evaluate(() => window.draftWrites.count)

  await composer.fill(text)
  await page.waitForFunction((count) => window.draftWrites.count > count, before)
  assert.equal(await page.evaluate(() => window.draftWrites.key), false, "autosave wrote the key")
  await composer.press("Enter")
  const notice = page.locator('[data-component="erpclaw-key-notice"]')
  await expect(notice).toContainText("This message holds something shaped like a Stripe key, so nothing was sent. Take it out and send again.")
  assert.equal((await composer.innerText()).includes(key), true, "the active draft lost its key")

  // Reopen the same session with the original sign-in URL and the same browser storage.
  await page.close()
  const reopened = await context.newPage()
  await reopened.goto(process.env.DRAFT_URL!, { waitUntil: "domcontentloaded" })
  const reopenedComposer = reopened.locator('[contenteditable="true"]').first()
  await reopenedComposer.waitFor({ timeout: 60000 })
  assert.equal((await reopenedComposer.innerText()).includes(key), false, "the reopened draft held the key")
  assert.equal(postedKey, false, "the browser posted the key")
} finally {
  await browser.close()
}
"""


def test_live_a_browser_draft_reopens_without_the_key(tmp_path, monkeypatch):
    from test_books_display import (_books_cookies, _browser_dir, _chromium_exe, _mint_code,
                                    _session_url, _start_world, _stop_world)

    chromium = _chromium_exe()
    books, chat, sid, provider, _url, proc = _start_world(
        tmp_path, "draft_key", [{"text": "Ready."}], monkeypatch, open_page=False)
    try:
        work = _browser_dir(tmp_path)
        script = work / "reopen-draft.ts"
        script.write_text(BROWSER_DRAFT, encoding="utf-8")
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        env = dict(os.environ, DRAFT_URL=_session_url(chat, sid), DRAFT_CHROMIUM=chromium,
                   DRAFT_SAMPLE=_stripe_key(), DRAFT_COOKIES=json.dumps(cookies))
        run = subprocess.run([_bun(), str(script)], cwd=work, env=env, text=True,
                             capture_output=True, timeout=180)
        assert run.returncode == 0, run.stderr.replace(env["DRAFT_SAMPLE"], "[sample]")
        assert provider.requests == []
    finally:
        _stop_world(books, chat, provider, proc)


# ---------------------------------------------------------------------------
# Live, through the built program and the stand-in model
# ---------------------------------------------------------------------------

def test_live_a_typed_key_stays_in_the_composer_and_nothing_is_sent(tmp_path):
    """Refuse a typed key, Clear and Stash it, reopen the full-screen chat, and retry the server prompt
    route with an existing clean ID. A plain turn withholds the books key. A photo and a PDF
    submitted with a later message carry their original contents to a model that accepts both."""
    import base64
    from io import BytesIO

    from fpdf import FPDF
    from PIL import Image, PngImagePlugin
    from sqlalchemy import update

    from chatside import mock_model as mock_model_mod
    from chatside import settings as S
    from erpclaw_core import door, models
    from test_books_results import LIVE_TODAY, _Books
    from test_fullscreen_no_photo import _Terminal, _paste
    from test_chatside_route_header import _resolve_chat_binary as _chat_binary
    from test_run_and_fullscreen_with_books import _run_env, _Screen, _wait_for
    from tests.support import chatcheck, chatdrive

    chat_path = _chat_binary()
    key = _stripe_key()
    book_key = _stripe_key()
    typed = f"Connect the payments with {key} please"
    line = LINE.format(kind="a Stripe key")

    with ExitStack() as stack:
        books = _Books("key_check")
        stack.callback(books.close)
        runtime_url = books.setup()
        assert door.books_marked(books.engines[0])
        with books.engines[0].begin() as conn:
            conn.execute(update(models.company).values(name=f"Legacy company {book_key}"))
        state_dir = tmp_path / "books-state"
        mail_dir = tmp_path / "mail"
        state_dir.mkdir()
        mail_dir.mkdir()
        books_env = dict(os.environ, ERPCLAW_DATABASE_URL=runtime_url, ERPCLAW_TODAY=LIVE_TODAY,
                         ERPCLAW_BOOKS_STATE_DIR=str(state_dir), ERPCLAW_MAIL_DIR=str(mail_dir))
        for name in ("ERPCLAW_ALLOW_OWNER_RUNTIME", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS",
                     "ERPCLAW_BOOKS_TOKEN"):
            books_env.pop(name, None)
        server, _drain, books_url = chatcheck.start_books_server(books_env)
        stack.callback(chatcheck.stop_process, server)

        model_server, mock_url = mock_model_mod.start([{"text": "Plain answer from the stand-in."}] * 4)
        stack.callback(model_server.server_close)
        stack.callback(model_server.shutdown)
        cfg = S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url)
        cfg["providers"]["mock"]["models"]["mock-small"]["capabilities"] = {"input": ["text", "image", "pdf"]}
        env, work = _run_env(tmp_path / "screen", books.token)
        env.pop("OPENCODE_PRINT_LOGS", None)
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

        def state(name: str) -> str:
            return "".join(f.read_text(encoding="utf-8") for f in Path(env["XDG_STATE_HOME"]).rglob(name))

        def log_text() -> str:
            return "".join(f.read_text(encoding="utf-8") for f in Path(env["XDG_DATA_HOME"]).rglob("*.log"))

        history = "prompt-history.jsonl"
        stash = "prompt-stash.jsonl"
        cli_key = _stripe_key()
        with ExitStack() as terminal:
            cli = _Screen([chat_path, "--standalone", "--prompt", f"Payments {cli_key}"], env, work)
            terminal.callback(cli.stop)
            assert _wait_for(lambda: cli_key[-8:] in cli.plain(), 90)
            assert _wait_for(lambda: "cli starting" in log_text(), 15)
        bad_option = subprocess.run([chat_path, "--prompt", f"Payments {cli_key}", "--unknown-option"],
                                    cwd=work, env=env, capture_output=True, timeout=15)
        assert bad_option.returncode != 0
        assert "cli process failed" in log_text()
        assert not any(cli_key[8:] in entry for entry in (log_text(), bad_option.stderr.decode(errors="replace")))

        editor = tmp_path / "observe-editor"
        editor.write_text("#!/bin/sh\ntouch \"$EDITOR_MARK\"\n", encoding="utf-8")
        editor.chmod(0o700)
        marker = tmp_path / "editor-started"
        env.update(VISUAL=str(editor), EDITOR_MARK=str(marker), TMPDIR=str(tmp_path))

        with ExitStack() as terminal:
            screen = _Screen([chat_path, "--standalone"], env, work)
            terminal.callback(screen.stop)
            grid = _Terminal()

            def visible(words: str) -> bool:
                return any(words in row for row in grid.update(screen.text()))

            def notice(rows: list[str]) -> bool:
                start = next((i for i, row in enumerate(rows) if "This message holds" in row), None)
                if start is None:
                    return False
                col = rows[start].index("This message holds")
                box = [row[col:].split("┃")[0] for row in rows[start:start + 5]]
                words = " ".join(" ".join(re.sub(r"\s+x\s*$", "", row) for row in box).split())
                return line in words

            def act_and_watch(action) -> None:
                grid.update(screen.text())
                grid.watch, grid.seen = notice, False
                action()

                def seen():
                    grid.update(screen.text())
                    return grid.seen

                assert _wait_for(seen, 20)

            def select_command(name: str) -> None:
                screen.send("\x10")
                assert _wait_for(lambda: visible("Search"), 10)
                screen.send(name)
                assert _wait_for(lambda: visible(name), 10)
                screen.send("\r")

            def enter_paste(prefix: str, pasted: str) -> None:
                screen.send(prefix)
                assert _wait_for(lambda: visible(prefix), 10)
                screen.send(_paste(pasted))
                assert _wait_for(lambda: visible("[Pasted ~3 lines]"), 10)

            assert _wait_for(lambda: visible("mock-small"), 90)
            # Neither piece matches alone. The prefix ends immediately before the collapsed paste.
            enter_paste("Payments sk_live_", key[8:] + "\nreceipt\nnotes")
            act_and_watch(lambda: screen.send("\r"))
            assert visible("Payments sk_live_") and visible("[Pasted ~3 lines]")
            assert not _wait_for(lambda: model_server.requests, 2)
            # Wait for the preceding toast to leave so the next check sees its own refusal.
            assert _wait_for(lambda: not visible("This message holds"), 15)
            act_and_watch(lambda: select_command("Open editor"))
            assert not marker.exists()
            assert _wait_for(lambda: not visible("This message holds"), 15)
            act_and_watch(lambda: select_command("Stash prompt"))
            assert visible("[Pasted ~3 lines]")
            screen.send("\x03")
            assert _wait_for(lambda: not visible("Payments sk_live_"), 10)

            screen.send("Ordinary cleared draft")
            assert _wait_for(lambda: visible("Ordinary cleared draft"), 10)
            select_command("Open editor")
            assert _wait_for(marker.exists, 10)
            assert _wait_for(lambda: visible("Ordinary cleared draft"), 10)
            screen.send("\x03")
            assert _wait_for(lambda: "Ordinary cleared draft" in state(history), 10)

            enter_paste("Ordinary stashed draft ", "one\ntwo\nthree")
            select_command("Stash prompt")
            assert _wait_for(lambda: "Ordinary stashed draft" in state(stash), 10)
            assert not any(key[8:] in saved for saved in (log_text(), state(history), state(stash)))
            assert model_server.requests == []

        with ExitStack() as terminal:
            screen = _Screen([chat_path, "--standalone"], env, work)
            terminal.callback(screen.stop)
            grid = _Terminal()
            assert _wait_for(lambda: visible("mock-small"), 90)
            screen.send("\x1b[A")
            assert _wait_for(lambda: visible("Ordinary cleared draft"), 10)
            select_command("Stash pop")
            assert _wait_for(lambda: visible("Ordinary stashed draft") and visible("[Pasted ~3 lines]"), 10)
            assert key[8:] not in screen.plain()
        for saved in (log_text(), state(history), state(stash)):
            assert key[8:] not in saved and cli_key[8:] not in saved
        assert model_server.requests == []

        chat = chatdrive.Chat(chat_path=chat_path, books_url=books_url, books_token=books.token,
                              books_today="2026-12-13", trial_dir=str(tmp_path / "trial"), settings=cfg,
                              keep_keys=())
        stack.callback(chat.stop)
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        route = f"/api/session/{sid}/prompt"
        message_id = "msg_" + secrets.token_hex(13)

        def prompt(text: str, **fields):
            return chat._request("POST", route, body={"id": message_id, "text": text, **fields}, sid=sid)

        def refused(text: str, **fields) -> None:
            with pytest.raises(chatdrive.ChatError) as error:
                prompt(text, **fields)
            error_text = str(error.value)
            assert "400" in error_text and line in error_text and '"field":"text"' in error_text
            assert key[-8:] not in error_text

        refused(typed)
        assert chat.raw_messages(sid) == []
        assert model_server.requests == []
        prompt("Secret: Santa gifts budget 200")
        chat.wait_idle(sid, 90)
        before = chat.raw_messages(sid)
        assert len(model_server.requests) == 1
        refused(typed)
        refused("Review this quote", metadata={"comments": [{"type": "quote", "text": typed}]})
        assert chat.raw_messages(sid) == before
        assert len(model_server.requests) == 1
        sent = json.dumps(model_server.requests)
        assert credentials.WITHHELD in sent and "A read tool answers at once" in sent
        assert key[-8:] not in sent and book_key[-8:] not in sent

        # The chat page sends these file parts after the attachment question is accepted.
        media_key = _stripe_key()
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Comment", media_key)
        png = BytesIO()
        Image.new("RGB", (2, 2), "gray").save(png, format="PNG", pnginfo=metadata)
        pdf = FPDF()
        pdf.set_title(media_key)
        pdf.add_page()
        files = []
        for mime, name, data in (("image/png", "receipt.png", png.getvalue()),
                                 ("application/pdf", "receipt.pdf", bytes(pdf.output()))):
            assert media_key.encode() in data
            uri = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
            files.append({"uri": uri, "name": name})
        chat._request("POST", route, body={
            "text": "Read these receipts", "files": files,
            "metadata": {"model": {"providerID": "mock", "modelID": "mock-small"}},
        }, sid=sid)
        chat.wait_idle(sid, 90)
        assert len(model_server.requests) == 2
        sent = json.dumps(model_server.requests[-1]["messages"])
        assert all(file["uri"] in sent for file in files)


def test_live_create_ids_are_refused_before_storage_or_logging(tmp_path):
    import sqlite3
    from contextlib import closing

    from chatside import settings
    from test_chatside_route_header import _resolve_chat_binary
    from tests.support import chatdrive

    binary = _resolve_chat_binary()
    url = "http://127.0.0.1:1"
    chat = chatdrive.Chat(chat_path=binary, books_url=url, books_token="testing",
                          books_today="2026-12-13", trial_dir=str(tmp_path),
                          settings=settings.render(books_url=url, model="mock/mock-small", mock_url=url))
    key = _stripe_key()
    nonce = "ses_" + secrets.token_hex(13)
    message_nonce = "msg_" + secrets.token_hex(13)
    try:
        chat.start()
        drain = chat._drain

        def create():
            return chat._request("POST", "/api/session", body={"id": nonce})[1]["data"]["id"]

        sid = create()
        assert sid == nonce and create() == sid
        route = f"/api/session/{sid}"
        database, = tmp_path.rglob("opencode-erpclaw.db")
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as conn:
            def rows():
                return [list(conn.execute(f'SELECT * FROM "{table}"')) for table in
                        ("session_v2", "session_message", "session_inbox", "event")]

            before = rows()
            for path, body, status in [
                ("/api/session", {"id": "se" + key}, 400),
                ("/api/session", {"id": key}, 400),
                ("/api/session", {"title": key}, 400),
                ("/api/session", {"metadata": {"receipt": {key: "paid"}}}, 400),
                (route + "/prompt", {"id": "msg_" + key, "text": "Read", "resume": False}, 400),
                (route + "/prompt", {"id": key, "text": "Read"}, 400),
                (route + "/synthetic", {"id": "msg_" + key, "text": "Read"}, 403),
                (route + "/compact", {"id": "msg_" + key}, 403),
                (route + "/shell", {"id": "msg_" + key, "command": "pwd"}, 403),
                ("/api/experimental/session/import", {"info": {"id": "ses_" + key}, "messages": []}, 403),
            ]:
                with pytest.raises(chatdrive.ChatError) as refused:
                    chat._request("POST", path, body=body)
                assert str(status) in str(refused.value) and key not in str(refused.value)
            assert rows() == before
            body = {"id": message_nonce, "text": "Read the receipt", "resume": False}
            item = chat._request("POST", route + "/prompt", body=body)[1]["data"]
            assert item["id"] == message_nonce
            assert chat._request("POST", route + "/prompt", body=body)[1]["data"]["id"] == item["id"]
            recorded = repr(rows())
            assert key not in recorded and nonce in recorded and message_nonce in recorded
    finally:
        chat.stop()
    logs = list(tmp_path.rglob("*.log"))
    assert logs and drain is not None
    output = drain.text() + "".join(path.read_text(errors="replace") for path in logs)
    assert key not in output
