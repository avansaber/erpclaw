"""The card display fixes.

Results shown open: a books tool never joins the timeline's activity
group, in both timelines, so a READ, RECEIPT or REFUSAL card stands on
its own row instead of folding under "Used 1 books_...". Other tools
keep their grouping; the presets do not change.

No stale dock line: while the chat draws the card, the dock shows
neither the books server's message ("... Open the page to answer.")
nor the approval's origin line ("<address> -- The card waits on the books
page."). The origin line stays only as the fallback, when the card
did not load.

No developer tips: opencode's tip toasts ("Control your browser",
"Use your voice") and the new-session provider tip ("Connect to 75+
providers ...") are gone with their dictionary keys.

Static checks and the ``bun`` suite beside the timeline run on a copy
of the pinned source with every patch applied in name order. Live
checks need ``ERPCLAW_CHAT_PATH`` (the built program): with the
stand-in model and made-up books, a read, a receipt and a refusal
each show open with no click; the dock holds no stale line while it
draws a waiting card and shows the origin line after a failed load;
and the served page and its scripts hold no tip text of any
dictionary at the pin and neither install address.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "17-erpclaw-books-display.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

PROJECTION = "packages/session-ui/src/timeline/projection.ts"
RULES = "packages/session-ui/src/timeline-next/rules.ts"
DOCK = "packages/app/src/session/requests/session-elicitation-dock.tsx"
SHELL = "packages/app/src/shell/shell.tsx"
TIPS_MODEL = "packages/app/src/tips/model.ts"
NEW_SESSION_VIEW = "packages/app/src/new-session/view.tsx"
I18N_DIR = "packages/app/src/runtime/i18n"
DISPLAY_TEST = "packages/session-ui/src/timeline/erpclaw-books-display.test.ts"

EXPECTED_BUN_PASS = 5

TIP_KEYS = ("tips.browse.title", "tips.browse.description",
            "tips.browse.install", "tips.hex.title",
            "tips.hex.description", "tips.hex.install")
PROVIDER_TIP_KEY = "home.providerTip"
REMOVED_KEYS = (PROVIDER_TIP_KEY,) + TIP_KEYS

INSTALL_ADDRESSES = (
    "https://chromewebstore.google.com/detail/mfnicocicmmlkpjnaffgihfjhdgjkdjg",
    "https://anoma.ly/hex/",
)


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
    pytest.skip("bun is missing: the books-display bun test needs it")


def _patch_files() -> list[str]:
    out = []
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" ")
            assert parts[-1].startswith("b/"), line
            out.append(parts[-1][2:])
    return out


def test_patch_exists_and_names_the_display_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "17-erpclaw-books-display.patch"
    _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    files = _patch_files()
    for name in (PROJECTION, RULES, DOCK, SHELL, TIPS_MODEL,
                 NEW_SESSION_VIEW, DISPLAY_TEST):
        assert name in files, f"{name} is not in the patch"
    dicts = [name for name in files if name.startswith(I18N_DIR + "/")]
    assert len(dicts) == 63, f"want the 63 dictionaries, got {len(dicts)}"
    rest = [name for name in files
            if name not in (PROJECTION, RULES, DOCK, SHELL, TIPS_MODEL,
                            NEW_SESSION_VIEW, DISPLAY_TEST)
            and not name.startswith(I18N_DIR + "/")]
    assert rest == [], f"the patch reaches past its files: {rest}"
    tests = [name for name in files if name.endswith(".test.ts")]
    assert tests == [DISPLAY_TEST], f"only the new bun test is added: {tests}"


def test_patches_readme_names_the_new_patch():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-display-clean") / "src"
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
    dst = tmp_path_factory.mktemp("opencode-display-patched") / "src"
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


def test_pin_folds_books_results_and_shows_tips_and_stale_lines(clean_tree):
    projection = (clean_tree / PROJECTION).read_text(encoding="utf-8")
    assert "isBooksTool" not in projection
    rules = (clean_tree / RULES).read_text(encoding="utf-8")
    assert "isBooksTool" not in rules
    dock = (clean_tree / DOCK).read_text(encoding="utf-8")
    assert "when={message()}" in dock
    assert "isBooksCard" not in dock
    shell = (clean_tree / SHELL).read_text(encoding="utf-8")
    assert "createTipToasts()" in shell
    tips = (clean_tree / TIPS_MODEL).read_text(encoding="utf-8")
    for address in INSTALL_ADDRESSES:
        assert address in tips, address
    en = (clean_tree / I18N_DIR / "en.ts").read_text(encoding="utf-8")
    for key in REMOVED_KEYS:
        assert f'"{key}"' in en, key
    view = (clean_tree / NEW_SESSION_VIEW).read_text(encoding="utf-8")
    assert "home.providerTip" in view
    assert "NewSessionTips" in view
    assert not (clean_tree / DISPLAY_TEST).exists()


def test_patched_timelines_keep_books_tools_on_their_own_row(patched_tree):
    projection = (patched_tree / PROJECTION).read_text(encoding="utf-8")
    assert 'from "../tools/erpclaw-books-results"' in projection
    assert projection.count("isBooksTool(content.name)") == 2, \
        "the detail branch and the legacy branch both let books tools stand alone"
    rules = (patched_tree / RULES).read_text(encoding="utf-8")
    assert 'from "../tools/erpclaw-books-results"' in rules
    assert "if (isBooksTool(content.name)) return undefined" in rules
    books_at = rules.index("if (isBooksTool(content.name)) return undefined")
    grouped_at = rules.index('if (detail[rule.category].placement === "grouped")')
    assert books_at < grouped_at, "books tools leave before the grouped check"
    # Other tools keep their grouping; the presets do not change.
    detail = (patched_tree / "packages/session-ui/src/timeline/detail.ts"
              ).read_text(encoding="utf-8")
    assert "isBooksTool" not in detail
    compact = detail[detail.index('id: "compact"'):detail.index('id: "quiet"')]
    assert 'tools: { placement: "grouped" }' in compact


def test_patched_dock_hides_the_message_block_and_the_origin_line(patched_tree):
    dock = (patched_tree / DOCK).read_text(encoding="utf-8")
    # The message block ("<title>. Open the page to answer.") stays for
    # other forms; a books card draws the card, never this line. The
    # words are never cut or matched: the gate is the card shape only.
    assert "when={!isBooksCard() && message()}" in dock
    assert "when={message()}" not in dock
    # The origin line shows only as the fallback, when the card neither
    # settled nor loaded; while the card loads, waits or settled, it
    # stays hidden.
    assert "when={!booksSettled() && booksLoadFailed()}" in dock
    assert "BOOKS_CARD_LOAD_FAILED_LINE" in dock
    assert "onLoadFailed={(failed) => setBooksLoadFailed(failed)}" in dock
    assert ("props.onLoadFailed(!shown && store.error() === "
            "BOOKS_CARD_LOAD_FAILED_LINE)") in dock
    # The fallback keeps the approval's one call; no other address is rendered.
    assert "booksApprovalLine(external().url)" in dock
    assert dock.count("external().url") == 3, dock.count("external().url")


def _iter_dict_files(tree: Path):
    for path in sorted((tree / I18N_DIR).glob("*.ts")):
        if path.name in ("machine.ts", "language.tsx",
                         "desktop-native.ts"):
            continue
        if path.name.endswith(".test.ts"):
            continue
        yield path


def test_patched_tree_shows_no_developer_tips(patched_tree):
    shell = (patched_tree / SHELL).read_text(encoding="utf-8")
    assert "createTipToasts" not in shell
    tips = (patched_tree / TIPS_MODEL).read_text(encoding="utf-8")
    assert "const tips: Tip[] = []" in tips
    for key in TIP_KEYS:
        assert key not in tips, key
    for address in INSTALL_ADDRESSES:
        assert address not in tips, address
    # The start is gone everywhere: the only mention left is the
    # definition itself, which nothing calls.
    holders = []
    for path in (patched_tree / "packages" / "app" / "src").rglob("*.ts*"):
        if path.is_symlink() or "node_modules" in path.parts:
            continue
        if "createTipToasts" in path.read_text(encoding="utf-8"):
            holders.append(path.relative_to(patched_tree).as_posix())
    assert holders == [TIPS_MODEL], holders
    assert "import { createTipToasts }" not in tips
    assert "createTipToasts()" not in tips.replace(
        "export function createTipToasts() {", "")
    # Every dictionary lost the six tips.* keys and the provider tip.
    dicts = list(_iter_dict_files(patched_tree))
    assert len(dicts) == 63, len(dicts)
    for path in dicts:
        text = path.read_text(encoding="utf-8")
        for key in REMOVED_KEYS:
            assert f'"{key}"' not in text, f"{path.name} still holds {key}"
    # A new session draws no provider tip.
    view = (patched_tree / NEW_SESSION_VIEW).read_text(encoding="utf-8")
    assert "home.providerTip" not in view
    assert "NewSessionTips" not in view
    assert "new-session-tip" not in view
    assert "new-session.provider-tip" not in view
    # The schema stays: the persistence test reads it.
    assert "export const ProviderTipSchema" in view


def test_bun_books_display(patched_tree):
    """The bun suite beside the timeline, on the patched tree.

    In both timelines a books tool call is not put in the activity
    group with the default (compact) setting; a non-books tool call
    still is.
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
    package = patched_tree / "packages" / "session-ui"
    r = subprocess.run([bun, "test", "src/timeline/erpclaw-books-display.test.ts"],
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
# Live: the built program shows results open, the dock without stale lines,
# and no tip text in the served page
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

REFUSAL_FIELDS = {"customer": "Acme Corporation", "items": [
    {"item": "Copper Wire", "quantity": "2", "warehouse": "East Wing"}]}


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
        self.db = _check_db_name(f"display_{tag}_{secrets.token_hex(4)}")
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


def _mint_code(books: _Books, name: str) -> str:
    """A fresh one-time sign-in code for the named person."""
    from erpclaw_core import administration

    engine = books.engines[0]
    with engine.begin() as conn:
        return administration.mint_sign_in_code(conn, name, "owner")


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


def _chromium_exe() -> str:
    override = os.environ.get("DISPLAY_CHROMIUM")
    if override:
        if Path(override).is_file():
            return override
        pytest.skip(f"DISPLAY_CHROMIUM is not a file: {override}")
    for tag in ("chromium-1255", "chromium-1208"):
        cand = (Path.home() / ".cache" / "ms-playwright" / tag
                / "chrome-linux64" / "chrome")
        if cand.is_file():
            return str(cand)
    pytest.skip("Chromium for the live browser check is missing")


def _browser_dir(tmp_path: Path) -> Path:
    """A folder whose node_modules resolve @playwright/test of the pin."""
    src = _resolve_source_dir()
    mods = src / "packages" / "app" / "node_modules"
    if not (mods / "@playwright" / "test" / "package.json").is_file():
        pytest.skip("opencode source folder has no installed @playwright/test")
    work = tmp_path / "display-browser"
    work.mkdir(exist_ok=True)
    link = work / "node_modules"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(mods)
    return work


def _session_url(chat, sid: str) -> str:
    """The web app's session address with this run's password as auth token."""
    base = chat._base_url
    password = chat._password
    assert base and password, "the chat is not started"
    key = base64.urlsafe_b64encode(base.encode()).decode().rstrip("=")
    token = base64.b64encode(f"opencode:{password}".encode()).decode()
    return f"{base}/server/{key}/session/{sid}?auth_token={urllib.parse.quote(token)}"


def _books_cookies(chat_base: str, name: str, code: str) -> list[dict]:
    """Sign in through the chat's /books proxy; Playwright cookies out."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = json.dumps({"name": name, "code": code}).encode()
    request = urllib.request.Request(
        chat_base + "/books/api/sign-in", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with opener.open(request, timeout=30) as response:
            assert response.status == 200, response.status
            payload = json.loads(response.read().decode())
            assert payload.get("name") == name, payload
            raw_cookies = response.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"books sign-in failed: HTTP {exc.code}") from None
    out = []
    for header in raw_cookies:
        first = header.split(";", 1)[0]
        if "=" not in first:
            continue
        cookie_name, _, value = first.partition("=")
        cookie_name = cookie_name.strip()
        if cookie_name in ("erpclaw_session", "erpclaw_csrf"):
            out.append({"name": cookie_name, "value": value.strip(),
                        "domain": "127.0.0.1", "path": "/"})
    assert {cookie["name"] for cookie in out} == {"erpclaw_session", "erpclaw_csrf"}, out
    return out


def _start_world(tmp_path: Path, tag: str, script: list, monkeypatch,
                 *, open_page: bool = True):
    """Made-up books, the books server, the mock model and the chat. Returns
    (books, chat, sid, mock_server, public_url, server_proc). The caller stops them.

    The results test uses the open page mode (the approval goes through
    the page client with no sign-in); the dock tests use the signed-in
    mode (the browser signs in through the proxy, as the person would).
    """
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
    if open_page:
        env["ERPCLAW_BOOKS_OPEN_PAGE"] = "1"
    else:
        env.pop("ERPCLAW_BOOKS_OPEN_PAGE", None)
    env["ERPCLAW_TODAY"] = LIVE_TODAY
    env["ERPCLAW_MAIL_DIR"] = str(mail_dir)
    env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
    env["TZ"] = "UTC"
    env.pop("ERPCLAW_BOOKS_TOOLS", None)
    env.pop("ERPCLAW_BOOKS_TOKEN", None)
    env.pop("ERPCLAW_ALLOW_OWNER_RUNTIME", None)
    try:
        server_proc, _server_drain, public_url = chatcheck.start_books_server(env)
    except Exception:
        books.close()
        raise
    # The proxy target: trial_env copies the process environment.
    monkeypatch.setenv("ERPCLAW_BOOKS_URL", public_url)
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


BROWSER_SCRIPT = r"""
// Live check: results stand open, the dock holds no stale line.
// Reads env (DISPLAY_URL, DISPLAY_EXE, DISPLAY_MODE, DISPLAY_EXPECT, DISPLAY_COOKIES)
// and prints one line "DISPLAY-RESULT {...}". No click opens a group.
import { chromium } from "@playwright/test"

const url = process.env.DISPLAY_URL ?? ""
const exe = process.env.DISPLAY_EXE ?? ""
const mode = process.env.DISPLAY_MODE ?? ""
const expected = JSON.parse(process.env.DISPLAY_EXPECT ?? "{}")
const cookies = JSON.parse(process.env.DISPLAY_COOKIES ?? "[]")

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker: the pin's own browser tests block them
    // (packages/app/e2e/regression/home.spec.ts), and the /sw.js fetch at
    // start otherwise fails now and then on a loaded machine, which the
    // pageerror check below would blame on the display. Nothing under test
    // uses the worker: the books calls are plain fetches.
    const context = await browser.newContext({ serviceWorkers: "block" })
    if (cookies.length > 0) await context.addCookies(cookies)
    if (mode === "loadfailed") {
      // The card fetch fails without an answer from the server, so the
      // dock falls back to the origin line.
      await context.route("**/books/api/cards/**", (route) => route.abort())
    }
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    const result: Record<string, unknown> = { ok: true, mode, pageerrors }
    if (mode === "results") {
      // A read, a receipt and a refusal each show their card at the
      // conversation level with no click. Older turns page out of the
      // DOM, so sweep from the bottom to the top, collecting each card
      // by its tool row's part id, until a full sweep finds nothing new.
      await page.waitForSelector('[data-component="erpclaw-books-result"]', { timeout: 90000 })
      const seen: Record<string, any> = {}
      const seenTriggers: Record<string, boolean> = {}
      await page.mouse.move(640, 300)
      for (let sweep = 0; sweep < 15; sweep++) {
        const visible = await page.evaluate(() =>
          Array.from(document.querySelectorAll('[data-component="erpclaw-books-result"]')).map((node) => {
            const el = node as HTMLElement
            const wrap = el.closest('[data-component="tool-part-wrapper"]')
            return {
              part: wrap?.getAttribute("data-timeline-part-id") ?? "",
              kind: el.getAttribute("data-kind") ?? "",
              text: (el.innerText ?? "").slice(0, 4000),
              inGroup: el.closest('[data-component="collapsed-tool-group"]') !== null,
              detailsOpen: Array.from(el.querySelectorAll("details")).map((d) => d.open),
            }
          }),
        )
        let fresh = false
        for (const card of visible) {
          const key = card.part !== "" ? card.part : `noid-${card.kind}-${card.text.slice(0, 50)}`
          if (!(key in seen)) {
            seen[key] = card
            fresh = true
          }
        }
        const triggers = await page.evaluate(() =>
          Array.from(document.querySelectorAll('[data-component="context-tool-group-trigger"]')).map((node) =>
            (((node as HTMLElement).innerText ?? "") as string).slice(0, 300),
          ),
        )
        for (const text of triggers) seenTriggers[text] = true
        const kinds = new Set(Object.values(seen).map((card: any) => card.kind))
        const want = (expected.kinds ?? []) as string[]
        if (!fresh && want.every((kind) => kinds.has(kind))) break
        await page.mouse.wheel(0, -1500)
        await page.waitForTimeout(800)
      }
      result.cards = Object.values(seen)
      result.triggers = Object.keys(seenTriggers)
    } else if (mode === "dock" || mode === "loadfailed") {
      await page.waitForSelector('[data-component="session-elicitation-dock"]', { timeout: 90000 })
      const dock = page.locator('[data-component="session-elicitation-dock"]').first()
      if (mode === "dock") {
        // The card is drawn and waits: the pill and the buttons show.
        await dock.locator('[data-slot="books-card-pill"]', { hasText: "Needs your OK" }).waitFor({ timeout: 60000 })
        await dock.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      } else {
        // The load failed: the origin line is the fallback.
        await dock.locator('[data-slot="elicitation-url"]', { hasText: "The card waits on the books page" }).waitFor({ timeout: 60000 })
      }
      result.dock = await page.evaluate(() => {
        const root = document.querySelector('[data-component="session-elicitation-dock"]') as HTMLElement | null
        if (!root) return null
        return {
          text: (root.innerText ?? "").slice(0, 6000),
          messageBlocks: root.querySelectorAll('[data-slot="question-details"]').length,
          originLines: root.querySelectorAll('[data-slot="elicitation-url"]').length,
          cards: root.querySelectorAll('[data-component="erpclaw-books-card"]').length,
          errorText: (root.querySelector('[data-slot="books-card-error"]') as HTMLElement | null)?.innerText ?? "",
        }
      })
    } else {
      throw new Error(`unknown mode: ${mode}`)
    }
    console.log("DISPLAY-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("DISPLAY-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 2000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, mode: str, expected: dict,
                 cookies: list[dict] | None = None) -> dict:
    bun = _resolve_bun()
    script = work / "live.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["DISPLAY_URL"] = url
    env["DISPLAY_EXE"] = _chromium_exe()
    env["DISPLAY_MODE"] = mode
    env["DISPLAY_EXPECT"] = json.dumps(expected)
    env["DISPLAY_COOKIES"] = json.dumps(cookies or [])
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=300, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("DISPLAY-RESULT "):] for line in out.splitlines()
             if line.startswith("DISPLAY-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def test_live_read_receipt_and_refusal_show_open(tmp_path, monkeypatch):
    """A read, a receipt and a refusal each show open with no click."""
    from tests.support import chatcheck, pageclient

    books, chat, sid, mock_server, public_url, server_proc = _start_world(
        tmp_path, "open", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
            {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
            {"text": ""},
            {"call": {"name": "books_create_invoice", "arguments": dict(REFUSAL_FIELDS)}},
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
        chat.prompt(sid, "Create an invoice for Acme Corporation: "
                         "2 x Copper Wire from the East Wing warehouse.")
        assert chat.wait_idle(sid, 120), "the refusal turn did not end"

        raw = chat.raw_messages(sid)
        parts = _tool_parts(raw)
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"
                  and json.loads(part["text"]).get("kind") == "posted"]
        assert len(posted) == 1, parts
        number = posted[0]["data"]["number"]
        assert number.startswith("INV-2026-"), posted[0]
        reads = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_get_metric"]
        assert len(reads) == 1, parts
        assert reads[0]["kind"] == "read", reads[0]
        refusals = [json.loads(part["text"]) for part in parts
                    if part["name"] == "books_create_invoice"
                    and json.loads(part["text"]).get("kind") == "refusal"]
        assert len(refusals) == 1, parts

        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "results", {"kinds": ["posted", "read", "refusal"]})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        cards = seen["cards"]
        assert len(cards) == 3, cards
        kinds = sorted(card["kind"] for card in cards)
        assert kinds == ["posted", "read", "refusal"], kinds
        for card in cards:
            assert card["inGroup"] is False, card["kind"]
            assert all(opened is False for opened in card["detailsOpen"]), card
        read = next(card for card in cards if card["kind"] == "read")
        assert read["detailsOpen"] == [False], read
        for mark in ("What was asked", "What ERPClaw returned", "receivables",
                     "56.00", "Acme Corporation"):
            assert mark in read["text"], read["text"]
        receipt = next(card for card in cards if card["kind"] == "posted")
        for mark in (number, "56.00", "Done"):
            assert mark in receipt["text"], receipt["text"]
        refusal = next(card for card in cards if card["kind"] == "refusal")
        assert "East Wing" in refusal["text"], refusal["text"]
        for trigger in seen["triggers"]:
            assert "books_" not in trigger, seen["triggers"]
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_dock_holds_no_stale_line_while_it_draws(tmp_path, monkeypatch):
    """With a waiting card drawn, the dock shows no message and no origin line."""
    from tests.support import chatcheck

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "dock", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch, open_page=False)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = chatcheck.wait_for_form(chat, set(), 120)
        assert form, "no approval form appeared for the invoice"
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "dock", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        dock = seen["dock"]
        assert dock is not None, "the dock did not open"
        assert dock["cards"] == 1, dock
        assert "Needs your OK" in dock["text"], dock["text"]
        assert dock["messageBlocks"] == 0, dock
        assert dock["originLines"] == 0, dock
        assert "Open the page to answer" not in dock["text"], dock["text"]
        assert "The card waits on the books page" not in dock["text"], dock["text"]
        assert "http://" not in dock["text"], dock["text"]
        assert "https://" not in dock["text"], dock["text"]
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_failed_card_load_shows_the_origin_line(tmp_path, monkeypatch):
    """After a failed card load the dock falls back to the origin line."""
    from tests.support import chatcheck

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "loadfailed", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch, open_page=False)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = chatcheck.wait_for_form(chat, set(), 120)
        assert form, "no approval form appeared for the invoice"
        assert form.get("url"), form
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "loadfailed", {})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        dock = seen["dock"]
        assert dock is not None, "the dock did not open"
        assert dock["originLines"] == 1, dock
        assert "The card waits on the books page" in dock["text"], dock["text"]
        assert "http://127.0.0.1" in dock["text"], dock["text"]
        assert "The card could not be loaded. Try again." in dock["errorText"], dock
    finally:
        _stop_world(books, chat, mock_server, server_proc)


# ---------------------------------------------------------------------------
# Serve: the built page and its scripts hold no tip text
# ---------------------------------------------------------------------------

SERVE_START_TIMEOUT = 90.0


def _made_up() -> str:
    # Built in parts so no literal credential sits in the tree.
    return "-".join(["display", "made", "up", "test", "only"])


def _dummy_books_entry() -> str:
    return "-".join(["dummy", "entry", "for", "display", "test"])


MADE_UP = _made_up()


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _no_proxy_env(env: dict) -> dict:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(name, None)
    return env


def _start_serve(chat_path: str, trial_dir: str, password: str):
    """Start ``serve`` with no --hostname (the loopback default)."""
    env = _no_proxy_env(S.trial_env(trial_dir))
    work = os.path.join(trial_dir, "work")
    cfg = S.render(books_url="http://127.0.0.1:9/", model="mock/mock-small",
                   mock_url="http://127.0.0.1:9/")
    with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    env["OPENCODE_PASSWORD"] = password
    env["ERPCLAW_BOOKS_TOKEN"] = _dummy_books_entry()
    env["ERPCLAW_TODAY"] = "2026-11-15"
    env["TZ"] = "UTC"
    port = _free_port()
    proc = subprocess.Popen(
        [chat_path, "serve", "--port", str(port)],
        env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    base_url = None
    deadline = time.monotonic() + SERVE_START_TIMEOUT
    tail = ""
    while time.monotonic() < deadline and proc.poll() is None:
        line = proc.stdout.readline()
        if line:
            tail = (tail + line)[-2000:]
            match = re.search(r"server listening on (\S+)", line)
            if match:
                base_url = match.group(1).rstrip("/")
                break
    if base_url is None:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        pytest.fail(f"serve did not start: {tail or 'no output'}")
    return proc, base_url, port


def _stop(proc) -> None:
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _request(url: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="GET")
    with opener.open(request, timeout=30) as response:
        return response.status, response.read(8000000)


def _same_origin_scripts(html: bytes) -> list[str]:
    found = []
    for match in re.finditer(rb'''(?:src|href)="([^"]+)"''',
                             html[:500000]):
        raw = match.group(1).decode("utf-8", "replace")
        if raw.startswith(("data:", "blob:", "mailto:")):
            continue
        if raw.startswith(("http://", "https://")):
            continue
        if raw.startswith("//"):
            continue
        found.append(raw)
    return sorted(set(found))


def _removed_texts() -> dict[str, list[str]]:
    """The dictionary texts patch 17 removes, by key.

    The patch is the source of truth: every removed ``"key": "value"``
    line (a value may sit on the next removed line) gives one text.
    """
    removed = [line[1:] for line in PATCH.read_text(encoding="utf-8").splitlines()
               if line.startswith("-") and not line.startswith("---")]
    texts: dict[str, list[str]] = {}
    index = 0
    while index < len(removed):
        match = re.match(r'^\s*"([^"]+)":\s*(.*)$', removed[index])
        if match and match.group(1) in REMOVED_KEYS:
            key, rest = match.group(1), match.group(2).strip()
            if rest == "":
                index += 1
                rest = removed[index].strip()
            value = re.match(r'^"(.*)",$', rest)
            assert value, rest
            texts.setdefault(key, []).append(value.group(1))
        index += 1
    for key in REMOVED_KEYS:
        assert len(texts.get(key, [])) == 63, (key, len(texts.get(key, [])))
    return texts


def test_built_page_and_scripts_hold_no_tip_text(tmp_path):
    """The served page and its scripts hold no removed tip text.

    The texts come from the patch itself: every ``tips.*`` and
    ``home.providerTip`` text the patch removes from every dictionary
    at the pin. (The static test proves the keys are gone from all 63
    dictionaries in source, which is what the build compiles from;
    this test proves the removal reached the served bundle, whose
    English dictionary it carries: a neighbouring kept text is
    asserted present so the scan has teeth.) Neither install address
    of the removed toasts is in the bundle either.
    """
    chat_path = _resolve_chat_binary()
    proc, base_url, _port = _start_serve(chat_path, str(tmp_path / "trial"), MADE_UP)
    try:
        status, html = _request(base_url + "/")
        assert status == 200, f"GET / gave {status}"
        bodies = [html]
        for path in _same_origin_scripts(html):
            _status, body = _request(base_url + path)
            bodies.append(body)
        assert len(bodies) > 1, "the page references no script"
        blob = b"\n".join(bodies).decode("utf-8", "replace")
        assert "Start next session in a new workspace" in blob, \
            "the English dictionary is not in the served bundle"
        for key in REMOVED_KEYS:
            assert key not in blob, f"the key {key} is in the built page"
        for address in INSTALL_ADDRESSES:
            assert address not in blob, f"the install address {address} is in the built page"
        texts = _removed_texts()
        for key in (PROVIDER_TIP_KEY, "tips.browse.title",
                    "tips.browse.description", "tips.hex.title",
                    "tips.hex.description"):
            for text in texts[key]:
                assert text not in blob, f"the {key} text is in the built page: {text[:60]!r}"
        # The install labels: only the long ones. Short generic words
        # ("Install" and its translations) name unrelated controls of
        # the app too; their keys are already proven gone above.
        for key in ("tips.browse.install", "tips.hex.install"):
            for text in texts[key]:
                if len(text) >= 10:
                    assert text not in blob, \
                        f"the {key} text is in the built page: {text[:60]!r}"
    finally:
        _stop(proc)
