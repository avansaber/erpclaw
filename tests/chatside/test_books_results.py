"""Reads, receipts and refusals as cards from the tool result's JSON.

Trust rule 2 is this part's core: the card is drawn from the books server's
JSON only, never from the model's text. One renderer for the books tools, in
a new module of ``opencode/packages/session-ui/src/``, registered by tool
name for every tool of the books server. The kinds: ``read`` (the fields
asked, then the rows and amounts), ``posted`` (the receipt), ``refusal``
(the reason and the choices; a choice only fills the next message),
``card_waits`` (the status line, no link, no token). Bad JSON shows the raw
text, never a made-up card.

Static checks and the ``bun`` suite beside the module run on a copy of the
pinned source with every patch applied in name order. Live checks need
``ERPCLAW_CHAT_PATH`` (the built program): with the stand-in model whose
replies hold no words, one read and one posted change are drawn from the
tool result, and a refusal choice fills the composer and sends nothing.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "11-erpclaw-books-results.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

RESULTS_TS = "packages/session-ui/src/tools/erpclaw-books-results.ts"
RESULTS_TEST = "packages/session-ui/src/tools/erpclaw-books-results.test.ts"
RESULTS_VIEW = "packages/session-ui/src/tools/erpclaw-books-results-view.tsx"
RENDERER = "packages/session-ui/src/tools/tool-renderer.tsx"
REGION = "packages/app/src/session/composer/region.tsx"

EXPECTED_BUN_PASS = 13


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
    pytest.skip("bun is missing: the books-results bun test needs it")


def test_patch_exists_and_names_the_books_result_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "11-erpclaw-books-results.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("erpclaw-books-results.ts", "erpclaw-books-results.test.ts",
                 "erpclaw-books-results-view.tsx", "tool-renderer.tsx",
                 "session/composer/region.tsx"):
        assert name in r.stdout, r.stdout
    # The approval and card changes own the dock folder: this patch stays out of it.
    assert "session/requests" not in r.stdout, r.stdout


def test_patches_readme_names_the_new_patch():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-reads-clean") / "src"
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
    dst = tmp_path_factory.mktemp("opencode-reads-patched") / "src"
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


def test_pin_knows_no_books_results(clean_tree):
    for rel in (RESULTS_TS, RESULTS_TEST, RESULTS_VIEW):
        assert not (clean_tree / rel).exists(), rel
    renderer = (clean_tree / RENDERER).read_text(encoding="utf-8")
    assert "erpclaw-books-results" not in renderer
    assert "isBooksTool" not in renderer
    region = (clean_tree / REGION).read_text(encoding="utf-8")
    assert "erpclaw:books-choice" not in region


def test_patched_source_registers_every_books_tool(patched_tree):
    renderer = (patched_tree / RENDERER).read_text(encoding="utf-8")
    assert "BooksResultsTool" in renderer
    assert "isBooksTool(name)" in renderer
    logic = (patched_tree / RESULTS_TS).read_text(encoding="utf-8")
    assert 'BOOKS_TOOL_PREFIX = "books_"' in logic
    assert '"books_"' in logic
    view = (patched_tree / RESULTS_VIEW).read_text(encoding="utf-8")
    for kind in ('"read"', '"posted"', '"refusal"', '"card_waits"'):
        assert kind in view, kind
    for mark in ("What was asked", "What ERPClaw returned", "Details"):
        assert mark in view, mark
    # No raw HTML: Solid escapes every interpolation.
    assert "innerHTML" not in view
    assert "dangerouslySetInnerHTML" not in view
    assert (patched_tree / RESULTS_TEST).is_file()


def test_patched_choice_fill_meets_the_listener_and_sends_nothing(patched_tree):
    logic = (patched_tree / RESULTS_TS).read_text(encoding="utf-8")
    assert 'BOOKS_CHOICE_EVENT = "erpclaw:books-choice"' in logic
    assert "fetch(" not in logic
    assert "XMLHttpRequest" not in logic
    region = (patched_tree / REGION).read_text(encoding="utf-8")
    assert '"erpclaw:books-choice"' in region
    assert "prompt.set(" in region


def test_bun_books_results(patched_tree):
    """The bun suite beside the module, on the patched tree.

    One test for each kind (``read``, ``posted``, ``refusal``,
    ``card_waits``) and one for bad JSON; a ``card_waits`` result whose
    JSON holds a link draws no link and no token; a choice fills the next
    message and sends nothing.
    """
    bun = _resolve_bun()
    package = patched_tree / "packages" / "session-ui"
    r = subprocess.run([bun, "test", "src/tools/erpclaw-books-results.test.ts"],
                       cwd=package, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, f"bun test failed:\n{r.stdout}\n{r.stderr}"
    out = r.stdout + r.stderr
    assert f"{EXPECTED_BUN_PASS} pass" in out, out
    assert "0 fail" in out, out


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
# Live: the built program draws from the tool result while the model says nothing
# ---------------------------------------------------------------------------

LIVE_TODAY = "2026-11-15"
SEED_TODAY = "2025-01-01"

SEED_STEPS = [
    ("set_up_company", {"name": "Stark Manufacturing", "currency": "USD",
                        "fiscal_year_start_month": 1, "date_order": "MDY",
                        "time_zone": "UTC", "books_start": "2025-01-01"}),
    ("add_customer", {"name": "Acme Corporation"}),
    ("add_item", {"name": "Copper Wire", "price": "28.00", "unit": "each",
                  "kind": "stock", "valuation_method": "fifo"}),
    ("record_opening_stock", {"lines": [{"item": "Copper Wire",
                                         "warehouse": "Main Warehouse",
                                         "quantity": "62", "rate": "18.00"}]}),
]

INVOICE_FIELDS = {"customer": "Acme Corporation",
                  "items": [{"item": "Copper Wire", "quantity": "2"}]}


def _resolve_chat_binary() -> str:
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


def _pg_server_url() -> str:
    url = os.environ.get("ERPCLAW_EVAL_PG_URL") or os.environ.get("ERPCLAW_PG_TEST_URL")
    if not url:
        pytest.skip("no PostgreSQL server for the live books: "
                    "ERPCLAW_EVAL_PG_URL / ERPCLAW_PG_TEST_URL is not set")
    return url


def _check_db_name(name: str) -> str:
    if not name or not name[0].isalpha() \
            or not all(char.isalnum() or char == "_" for char in name):
        raise ValueError(f"bad database name: {name!r}")
    return name


class _Books:
    """Throwaway made-up books for one live test, dropped afterwards."""

    def __init__(self, tag: str):
        from sqlalchemy.engine import make_url

        self.tag = tag
        self.server = make_url(_pg_server_url())
        self.db = _check_db_name(f"reads_{tag}_{secrets.token_hex(4)}")
        self.role = _check_db_name(f"{self.db}_rt")
        self.password = secrets.token_hex(16)
        self.engines: list = []
        self.token = ""

    def setup(self) -> str:
        """Build the books, mint the owner's token. Returns the runtime URL."""
        import sqlalchemy
        from sqlalchemy.pool import NullPool

        from erpclaw_core import administration, door, setup
        from erpclaw_core.db import EVAL_MARK, make_engine, mark_demo
        from erpclaw_core.grants import apply_grants

        admin = sqlalchemy.create_engine(
            self.server.render_as_string(hide_password=False),
            isolation_level="AUTOCOMMIT", poolclass=NullPool)
        try:
            with admin.connect() as conn:
                conn.exec_driver_sql(
                    f'CREATE ROLE "{self.role}" LOGIN PASSWORD \'{self.password}\'')
                conn.exec_driver_sql(
                    f'CREATE DATABASE "{self.db}" TEMPLATE template0')
        finally:
            admin.dispose()
        owner_url = self.server.set(database=self.db)
        engine = make_engine(owner_url.render_as_string(hide_password=False))
        self.engines.append(engine)
        setup.create_own_books(engine, runtime_role=self.role)
        mark_demo(engine, EVAL_MARK)
        old_today = os.environ.get("ERPCLAW_TODAY")
        os.environ["ERPCLAW_TODAY"] = SEED_TODAY
        try:
            owner = door.person(engine, "owner")
            for action, fields in SEED_STEPS:
                card = door.act(engine, action, dict(fields), owner, None)
                assert isinstance(card, dict) and card.get("kind") == "card", \
                    f"seed {action}: {card!r}"
                posted = door.approve(engine, card["card_id"], card["digest"], owner)
                assert isinstance(posted, dict) and posted.get("kind") == "posted", \
                    f"seed {action}: {posted!r}"
        finally:
            if old_today is None:
                os.environ.pop("ERPCLAW_TODAY", None)
            else:
                os.environ["ERPCLAW_TODAY"] = old_today
        with engine.begin() as conn:
            apply_grants(conn, self.role)
            self.token = administration.issue_token(conn, "owner")
        assert self.token and self.token.strip()
        runtime = self.server.set(database=self.db, username=self.role,
                                  password=self.password)
        return runtime.render_as_string(hide_password=False)

    def close(self) -> None:
        import sqlalchemy
        from sqlalchemy.pool import NullPool

        for engine in self.engines:
            try:
                engine.dispose()
            except Exception:
                pass
        self.engines = []
        try:
            admin = sqlalchemy.create_engine(
                self.server.render_as_string(hide_password=False),
                isolation_level="AUTOCOMMIT", poolclass=NullPool)
            try:
                with admin.connect() as conn:
                    conn.exec_driver_sql(
                        f'DROP DATABASE IF EXISTS "{self.db}" WITH (FORCE)')
                    conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{self.role}"')
            finally:
                admin.dispose()
        except Exception:
            pass


def _tool_parts(raw: list) -> list[dict]:
    """Completed tool parts of the raw messages: {name, text} each."""
    out = []
    for message in raw:
        if not isinstance(message, dict) or message.get("type") != "assistant":
            continue
        for part in message.get("content") or []:
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            state = part.get("state") or {}
            if state.get("status") != "completed":
                continue
            texts = [item.get("text", "") for item in state.get("content") or []
                     if isinstance(item, dict) and item.get("type") == "text"]
            out.append({"name": part.get("name"), "text": "\n".join(texts)})
    return out


def _assistant_texts(raw: list) -> list[str]:
    out = []
    for message in raw:
        if not isinstance(message, dict) or message.get("type") != "assistant":
            continue
        for part in message.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "text":
                out.append(part.get("text") or "")
    return out


def _user_count(chat, sid: str) -> int:
    return sum(1 for message in chat.raw_messages(sid)
               if isinstance(message, dict) and message.get("type") == "user")


def _chromium_exe() -> str:
    override = os.environ.get("READS_CHROMIUM")
    if override:
        if Path(override).is_file():
            return override
        pytest.skip(f"READS_CHROMIUM is not a file: {override}")
    cand = (Path.home() / ".cache" / "ms-playwright" / "chromium-1208"
            / "chrome-linux64" / "chrome")
    if cand.is_file():
        return str(cand)
    pytest.skip(f"Chromium for the live browser check is missing: {cand}")


def _browser_dir(tmp_path: Path) -> Path:
    """A folder whose node_modules resolve @playwright/test of the pin."""
    src = _resolve_source_dir()
    mods = src / "packages" / "app" / "node_modules"
    if not (mods / "@playwright" / "test" / "package.json").is_file():
        pytest.skip("opencode source folder has no installed @playwright/test")
    work = tmp_path / "reads-browser"
    work.mkdir(exist_ok=True)
    link = work / "node_modules"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(mods)
    return work


BROWSER_SCRIPT = r"""
// Live check: the served web app draws the books cards from the tool
// result's JSON. Reads env (READS_URL, READS_EXE, READS_MODE, READS_EXPECT) and
// prints one line "READS-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.READS_URL ?? ""
const exe = process.env.READS_EXE ?? ""
const mode = process.env.READS_MODE ?? ""
const expected = JSON.parse(process.env.READS_EXPECT ?? "{}")

function cardInfo(card: any) {
  return card.evaluate((node: HTMLElement) => ({
    kind: node.getAttribute("data-kind"),
    text: (node.innerText ?? "").slice(0, 4000),
    links: node.querySelectorAll("a").length,
    detailsOpen: Array.from(node.querySelectorAll("details")).map((d) => d.open),
  }))
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    const page = await browser.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    // Books tools stand on their own rows: each named tool's
    // card shows at the conversation level with no click. The timeline
    // virtualizes off-screen rows, so each card is read right after it
    // is scrolled into view, in turn order.
    const tools: string[] = expected.tools ?? []
    await page.waitForFunction(
      (want) => document.querySelectorAll('[data-component="erpclaw-books-result"]').length >= want,
      tools.length,
      { timeout: 90000 },
    )
    const cards = page.locator('[data-component="erpclaw-books-result"]')
    const infos: any[] = []
    const debugGroups: any[] = []
    for (let index = 0; index < tools.length; index++) {
      const card = cards.nth(index)
      await card.scrollIntoViewIfNeeded({ timeout: 10000 })
      const inGroup = await card.evaluate(
        (el) => el.closest('[data-component="collapsed-tool-group"]') !== null,
      )
      if (inGroup) throw new Error("card " + index + " sits folded in a group")
      try {
        await card.waitFor({ timeout: 30000 })
      } catch {
        throw new Error("tool row " + index + " drew no books card")
      }
      infos.push(await cardInfo(card))
    }
    if (infos.length === 0) {
      const diag = await page.evaluate(() => ({
        href: location.href,
        title: document.title,
        bodyHead: (document.body?.innerText ?? "").slice(0, 1500),
      }))
      throw new Error("no books card: " + JSON.stringify(diag).slice(0, 2500))
    }
    const result: Record<string, unknown> = {
      ok: true,
      mode,
      count: infos.length,
      infos,
      pageerrors,
      debugGroups,
    }
    if (mode === "choice") {
      const button = page.locator('[data-slot="books-choice"]', { hasText: expected.choice }).first()
      await button.waitFor({ timeout: 30000 })
      await button.click()
      await page.waitForTimeout(1500)
      const composer = await page.evaluate(() => {
        const found: { selector: string; text: string }[] = []
        const tryAll = (selector: string, roots: Element[]) => {
          for (const root of roots.slice(0, 4)) {
            const el = root as HTMLElement
            found.push({ selector, text: ((el.innerText ?? el.textContent ?? "") as string).slice(0, 500) })
          }
        }
        tryAll("contenteditable", Array.from(document.querySelectorAll('[contenteditable="true"]')))
        tryAll("textarea", Array.from(document.querySelectorAll("textarea")))
        tryAll("textbox-role", Array.from(document.querySelectorAll('[role="textbox"]')))
        return found
      })
      result.composer = composer
    }
    console.log("READS-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("READS-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 2000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, mode: str, expected: dict) -> dict:
    bun = _resolve_bun()
    script = work / "live.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["READS_URL"] = url
    env["READS_EXE"] = _chromium_exe()
    env["READS_MODE"] = mode
    env["READS_EXPECT"] = json.dumps(expected)
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=300, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("READS-RESULT "):] for line in out.splitlines()
             if line.startswith("READS-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _session_url(chat, sid: str) -> str:
    """The web app's session address with this run's password as auth token."""
    base = chat._base_url
    password = chat._password
    assert base and password, "the chat is not started"
    key = base64.urlsafe_b64encode(base.encode()).decode().rstrip("=")
    token = base64.b64encode(f"opencode:{password}".encode()).decode()
    return f"{base}/server/{key}/session/{sid}?auth_token={urllib.parse.quote(token)}"


def _start_world(tmp_path: Path, tag: str, script: list, monkeypatch):
    """Made-up books, the books server, the mock model and the chat. Returns
    (books, chat, sid, mock_server, public_url). The caller stops them."""
    from tests.support import chatcheck, chatdrive

    chat_path = _resolve_chat_binary()
    books = _Books(tag)
    try:
        runtime_url = books.setup()
    except Exception:
        books.close()
        raise
    state_dir = tmp_path / "books-state"
    state_dir.mkdir(exist_ok=True)
    mail_dir = tmp_path / "mail"
    mail_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("ERPCLAW_BOOKS_STATE_DIR", str(state_dir))
    env = dict(os.environ)
    env["ERPCLAW_DATABASE_URL"] = runtime_url
    env["ERPCLAW_BOOKS_OPEN_PAGE"] = "1"
    env["ERPCLAW_TODAY"] = LIVE_TODAY
    env["ERPCLAW_MAIL_DIR"] = str(mail_dir)
    env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
    env["TZ"] = "UTC"
    env.pop("ERPCLAW_BOOKS_TOOLS", None)
    env.pop("ERPCLAW_BOOKS_TOKEN", None)
    # The suite's own conftest allows owner-as-runtime; these books use a
    # genuine runtime login, so the escape stays off.
    env.pop("ERPCLAW_ALLOW_OWNER_RUNTIME", None)
    try:
        server_proc, server_drain, public_url = chatcheck.start_books_server(env)
    except Exception:
        books.close()
        raise
    mock_server, mock_url = mock_model_mod.start(list(script))
    chat = None
    try:
        cfg = S.render(books_url=public_url, model="mock/mock-small",
                       mock_url=mock_url)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=public_url,
            books_token=books.token,
            books_today=LIVE_TODAY,
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        return books, chat, sid, mock_server, public_url, server_proc
    except Exception:
        try:
            if chat is not None:
                chat.stop()
        except Exception:
            pass
        try:
            mock_server.shutdown()
            mock_server.server_close()
        except Exception:
            pass
        chatcheck.stop_process(server_proc)
        books.close()
        raise


def _stop_world(books, chat, mock_server, server_proc) -> None:
    from tests.support import chatcheck

    try:
        if chat is not None:
            chat.stop()
    except Exception:
        pass
    try:
        mock_server.shutdown()
        mock_server.server_close()
    except Exception:
        pass
    try:
        chatcheck.stop_process(server_proc)
    except Exception:
        pass
    try:
        books.close()
    except Exception:
        pass


def test_live_read_and_posted_drawn_while_the_model_says_nothing(tmp_path, monkeypatch):
    """One read and one posted change, drawn from the tool result in the browser."""
    from tests.support import chatcheck, pageclient

    books, chat, sid, mock_server, public_url, server_proc = _start_world(
        tmp_path, "draw", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
            {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = chatcheck.wait_for_form(chat, set(), 120)
        assert form, "no approval form appeared for the invoice"
        page_token = pageclient.token_from_link(form["url"])
        answered = pageclient.Page(public_url).yes(page_token)
        assert answered.get("state") == "posted", answered
        assert chat.wait_idle(sid, 120), "the invoice turn did not end"
        chat.prompt(sid, "How much do our customers owe us in total?")
        assert chat.wait_idle(sid, 120), "the read turn did not end"

        raw = chat.raw_messages(sid)
        parts = _tool_parts(raw)
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"]
        assert len(posted) == 1, parts
        assert posted[0]["kind"] == "posted", posted[0]
        number = posted[0]["data"]["number"]
        assert number.startswith("INV-2026-"), posted[0]
        reads = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_get_metric"]
        assert len(reads) == 1, parts
        assert reads[0]["kind"] == "read", reads[0]
        assert reads[0]["data"]["value"] == "56.00", reads[0]
        for text in _assistant_texts(raw):
            assert text.strip() == "", f"the model said: {text!r}"

        seen = _run_browser(
            _browser_dir(tmp_path), _session_url(chat, sid), "cards",
            {"tools": ["books_create_invoice", "books_get_metric"]})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        infos = seen["infos"]
        kinds = sorted(info["kind"] for info in infos)
        assert "read" in kinds and "posted" in kinds, kinds
        read = next(info for info in infos if info["kind"] == "read")
        for mark in ("What was asked", "What ERPClaw returned", "receivables",
                     "56.00", "Acme Corporation"):
            assert mark in read["text"], read["text"]
        assert read["detailsOpen"] == [False], read
        receipt = next(info for info in infos if info["kind"] == "posted")
        for mark in (number, "56.00", "Done"):
            assert mark in receipt["text"], receipt["text"]
        for info in infos:
            assert info["links"] == 0, info
            assert page_token not in info["text"], info["kind"]
            assert "/a/" not in info["text"], info["kind"]
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_refusal_choice_fills_the_next_message_and_sends_nothing(tmp_path, monkeypatch):
    """A refusal card's choice fills the composer; nothing is sent."""
    bad_fields = {"customer": "Acme Corporation", "items": [
        {"item": "Copper Wire", "quantity": "2", "warehouse": "East Wing"}]}
    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "choice", [
            {"call": {"name": "books_create_invoice", "arguments": bad_fields}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: "
                         "2 x Copper Wire from the East Wing warehouse.")
        assert chat.wait_idle(sid, 120), "the refusal turn did not end"

        raw = chat.raw_messages(sid)
        parts = _tool_parts(raw)
        refusals = [json.loads(part["text"]) for part in parts
                    if part["name"] == "books_create_invoice"]
        assert len(refusals) == 1, parts
        assert refusals[0]["kind"] == "refusal", refusals[0]
        labels = [choice["label"] for choice in refusals[0]["choices"]]
        assert len(labels) == 1, refusals[0]
        assert labels[0].startswith("Main Warehouse"), refusals[0]
        choice_label = labels[0]
        for text in _assistant_texts(raw):
            assert text.strip() == "", f"the model said: {text!r}"

        users_before = _user_count(chat, sid)
        with mock_server.lock:
            requests_before = len(mock_server.requests)
        seen = _run_browser(
            _browser_dir(tmp_path), _session_url(chat, sid), "choice",
            {"tools": ["books_create_invoice"], "choice": choice_label})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        infos = seen["infos"]
        assert [info["kind"] for info in infos] == ["refusal"], infos
        assert "East Wing" in infos[0]["text"], infos[0]["text"]
        filled = [entry for entry in seen["composer"]
                  if entry["text"].strip() == choice_label]
        assert filled, seen["composer"]
        time.sleep(2)
        assert _user_count(chat, sid) == users_before
        with mock_server.lock:
            assert len(mock_server.requests) == requests_before
    finally:
        _stop_world(books, chat, mock_server, server_proc)
