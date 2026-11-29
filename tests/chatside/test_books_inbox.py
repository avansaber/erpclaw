"""The inbox in the same window for a different approver.

A panel in the web app (the ``/inbox`` route) shows the books server's
waiting list (``GET /books/api/waiting``, through the one-origin proxy): "Waiting
for your OK" first, then "Done today". Each waiting card is answered with
the card's code: the draw moved from the dock into ``books-card-panel.tsx``
(``BooksCardView``), shared by the dock and the inbox, while the answer
and the poll stay in ``books-card.ts`` untouched, so a card looks and
behaves the same in the chat and in the inbox. The list updates by poll
(every 3 seconds, as the books server's waiting page); a 401 shows the
sign-in card (the sign-in change; until then, the card's sign-in line).

Static checks and the ``bun`` suite beside ``books-inbox.ts`` run on a
copy of the pinned source with every patch applied in name order. Live
checks need ``ERPCLAW_CHAT_PATH`` (the built program): with the stand-in
model and made-up books, the first person asks for a change that the
second must approve and sees "Waits for another person"; the second
approves from the panel and the first person's card settles in the chat;
and when the asker can approve, the dock card settles in the chat through
the books server's completion notice (the card's poll and the notice). A card
answered in the inbox stays drawn with its line after the list's poll
drops it from the waiting group. A leak
check over a whole inbox run proves the token is nowhere but the books
calls. Each live run records every answer of both pages (method, address
and status) and fails on any refusal of the chat server (403, the
allow list): the inbox calls only allowed routes and the ``/books/``
proxy.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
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

PATCH = REPO / "chatside" / "patches" / "13-erpclaw-books-inbox.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BOOKS_PANEL = "packages/app/src/session/requests/books-card-panel.tsx"
BOOKS_INBOX = "packages/app/src/session/requests/books-inbox.ts"
BOOKS_INBOX_ROUTE = "packages/app/src/session/requests/books-inbox-route.tsx"
BOOKS_INBOX_TEST = "packages/app/src/session/requests/books-inbox.test.ts"
BOOKS_INBOX_PRELOAD = "packages/app/src/session/requests/books-inbox-tsx-preload.ts"
DOCK = "packages/app/src/session/requests/session-elicitation-dock.tsx"
ROUTES = "packages/app/src/shell/routes/routes.tsx"
LAYOUT = "packages/app/src/shell/state/layout.tsx"
TITLEBAR = "packages/app/src/shell/titlebar/titlebar.tsx"

EXPECTED_BUN_PASS = 16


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
    pytest.skip("bun is missing: the inbox bun test needs it")


def test_patch_exists_and_stays_inside_the_inbox_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "13-erpclaw-books-inbox.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-card-panel.tsx", "books-inbox.ts",
                 "books-inbox-route.tsx", "books-inbox.test.ts",
                 "books-inbox-tsx-preload.ts",
                 "session-elicitation-dock.tsx", "routes.tsx",
                 "layout.tsx", "titlebar.tsx"):
        assert name in r.stdout, r.stdout
    # This part touches the dock folder and the shell's route table only:
    # no books server, no engine, no CLI proxy, and none of the files the
    # the approval, card, results or sign-in parts own (their detect, fetch layer, results and
    # sign-in stay byte-identical, so patch 14 still applies after this one).
    for name in ("packages/cli", "packages/core", "packages/server",
                 "books-approval", "books-card.ts", "books-card.test.ts",
                 "books-sign-in", "erpclaw-books-results",
                 "elicitation-controller"):
        assert name not in r.stdout, r.stdout
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    assert len(files) == 9, files
    for name in files:
        assert ("session/requests/" in name or "shell/routes/" in name
                or "shell/state/" in name or "shell/titlebar/" in name), name


def test_patches_readme_names_the_new_patch_in_order():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    before = text.index("12-erpclaw-books-proxy.patch")
    here = text.index(PATCH.name)
    after = text.index("14-erpclaw-books-sign-in.patch")
    assert before < here < after, "patch 13 must sit after 12 and before 14"


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-inbox-clean") / "src"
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
    dst = tmp_path_factory.mktemp("opencode-inbox-patched") / "src"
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


def test_pin_knows_no_inbox(clean_tree):
    for rel in (BOOKS_PANEL, BOOKS_INBOX, BOOKS_INBOX_ROUTE,
                BOOKS_INBOX_TEST, BOOKS_INBOX_PRELOAD):
        assert not (clean_tree / rel).exists(), rel
    dock = (clean_tree / DOCK).read_text(encoding="utf-8")
    assert "books-card-panel" not in dock
    assert "BooksCardView" not in dock
    routes = (clean_tree / ROUTES).read_text(encoding="utf-8")
    assert "/inbox" not in routes
    assert "BooksInbox" not in routes
    layout = (clean_tree / LAYOUT).read_text(encoding="utf-8")
    assert '{ type: "inbox" }' not in layout
    titlebar = (clean_tree / TITLEBAR).read_text(encoding="utf-8")
    assert 'case "inbox":' not in titlebar


def test_patched_source_holds_the_inbox_store(patched_tree):
    src = (patched_tree / BOOKS_INBOX).read_text(encoding="utf-8")
    for part in ("export function booksInboxToken",
                 "export function booksInboxGroups",
                 "export function createBooksInbox",
                 "BOOKS_INBOX_POLL_MS = 3000",
                 'BOOKS_INBOX_PATH = "/books/api/waiting"',
                 "BOOKS_INBOX_SIGN_IN_LINE",
                 "BOOKS_INBOX_LOAD_FAILED_LINE",
                 "BOOKS_INBOX_EMPTY_LINE",
                 "booksFetch", "booksSignIn",
                 "application/json"):
        assert part in src, part
    # Every books request goes through the one layer: no raw fetch() for a
    # books path in this module.
    assert src.count("fetch(") == 0, src.count("fetch(")
    assert (patched_tree / BOOKS_INBOX_TEST).is_file()
    assert (patched_tree / BOOKS_INBOX_PRELOAD).is_file()


def test_patched_panel_shares_c5s_draw(patched_tree):
    panel = (patched_tree / BOOKS_PANEL).read_text(encoding="utf-8")
    for part in ('from "./books-card"', "BooksCardView", "erpclaw-books-card",
                 "books-card-yes", "books-card-no", "books-card-change-open",
                 "books-card-note", "books-card-change-send", "books-card-pill",
                 "books-card-rows", "books-card-warnings", "books-card-details",
                 "books-card-question", "books-card-state", "books-card-foot",
                 "books-card-error", "books-card-notice", "books-card-result",
                 "books-card-number", "Show details", "What the books get",
                 "Filled in for you", "Prepared by", "Yes, go ahead",
                 "Change something", "BOOKS_CARD_QUESTION", "booksStateLine",
                 "booksRowsFirstCompany", "New ledger rows"):
        assert part in panel, part
    # The token never renders: the panel takes a store, never a URL, and no
    # token-named attribute or interpolation exists.
    assert "data-token" not in panel
    assert "token}" not in panel
    assert "{token" not in panel
    # The panel draws outside session routes too, so it uses no server SDK.
    assert "useServerSDK" not in panel
    assert "external().url" not in panel


def test_patched_dock_delegates_the_draw_and_keeps_its_wiring(patched_tree):
    dock = (patched_tree / DOCK).read_text(encoding="utf-8")
    assert 'from "./books-card-panel"' in dock
    assert "return <BooksCardView store={store} />" in dock
    # The dock keeps its token parse, store, form hooks and settle effect.
    for part in ("booksCardToken(props.request)",
                 "createBooksCard({ token })",
                 "BOOKS_CARD_UNKNOWN_LINE",
                 "form.replied", "form.cancelled", "store.refresh()"):
        assert part in dock, part
    # The approval's guards stay (pinned on this same tree).
    assert "if (!isBooksCard()) dock.reply()" in dock
    assert "booksApprovalLine(external().url)" in dock
    assert dock.count("external().url") == 3, dock.count("external().url")
    # The draw itself moved out: no card frame, question or button is left.
    for part in ("BOOKS_CARD_QUESTION", "books-card-yes", "books-card-no",
                 "Show details", "New ledger rows"):
        assert part not in dock, part


def test_patched_routes_table_names_the_inbox(patched_tree):
    routes = (patched_tree / ROUTES).read_text(encoding="utf-8")
    assert "BooksInboxRoute" in routes
    assert 'path="/inbox"' in routes
    # Never /books: that prefix belongs to the one-origin proxy, which answers it
    # before the web app (the proxy refuses unknown books paths).
    assert 'path="/books' not in routes
    route = (patched_tree / BOOKS_INBOX_ROUTE).read_text(encoding="utf-8")
    for part in ("BooksInboxRoute", "createBooksInbox", "createBooksCard",
                 "BooksCardView", "Waiting for your OK", "Done today",
                 "books-inbox-waiting-title", "books-inbox-done-title",
                 "books-inbox-done-line", "books-inbox-empty",
                 "books-inbox-error", "erpclaw-books-inbox",
                 "booksInboxToken", "booksPill"):
        assert part in route, part
    # One card per waiting token, keyed so a new card on top never mixes
    # the cards' stores.
    assert "by={(token) => token}" in route
    # A card answered here stays drawn after the list drops it: each answer of the card's store marks it first.
    for part in ("answeredHere", "onAnswer={() => keep(token())}",
                 "answerYes: () => {", "answerNo: () => {", "sendChange: () => {",
                 "waitingTokens().length === 0"):
        assert part in route, part
    # The token never renders here either: no token interpolation, and the
    # only "token}" is the Key prop above (matched by an exact count).
    assert "data-token" not in route
    assert "{token}" not in route
    assert "${token}" not in route
    assert route.count("token}") == 1, route.count("token}")
    assert "/a/" not in route
    # The route mounts outside the session providers, so it uses no SDK.
    assert "useServerSDK" not in route
    assert "useData" not in route


def test_patched_shell_knows_the_inbox_route(patched_tree):
    layout = (patched_tree / LAYOUT).read_text(encoding="utf-8")
    assert '| { type: "inbox" }' in layout
    assert 'if (parts[0] === "inbox") return { type: "inbox" }' in layout
    titlebar = (patched_tree / TITLEBAR).read_text(encoding="utf-8")
    assert 'case "inbox":' in titlebar


def test_bun_token_groups_poll_401_and_draw(patched_tree):
    """The bun suite beside books-inbox.ts, on the patched tree.

    One behaviour each: the token parse of a waiting link
    (only the server's exact link shape); the two groups (mine then
    others, link-less waiting entries dropped, done kept); the poll's
    interval and updates; the 401 sign-in (retry on success, the sign-in
    line and a stopped poll on decline or a second 401); the load-failed
    line with the poll kept; dispose; and the draw of both groups with
    The card (with its Yes button and question), where no token renders.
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
    app = patched_tree / "packages" / "app"
    r = subprocess.run(
        [bun, "test", "--conditions=browser", "--isolate",
         "--preload", "./happydom.ts",
         "--preload", "./src/session/requests/books-inbox-tsx-preload.ts",
         "./src/session/requests/books-inbox.test.ts"],
        cwd=app, capture_output=True, text=True, timeout=240)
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
# Live: two browser contexts, made-up books, the stand-in model. One chat
# server serves one person (trust rule 6), so the second person uses a
# second chat server; the books sign-in inside each browser context is the
# books server's own.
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
        self.db = _check_db_name(f"inbox_{tag}_{secrets.token_hex(4)}")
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

    def token_for(self, name: str) -> str:
        """The engine token of one more person (for their chat server)."""
        from erpclaw_core import administration

        with self.engines[0].begin() as conn:
            token = administration.issue_token(conn, name)
        assert token and token.strip()
        return token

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


def _add_bookkeeper(books: _Books, name: str = "Ana") -> None:
    """A person with view and draft only: they may prepare, never approve."""
    from sqlalchemy import select

    from erpclaw_core import administration
    from erpclaw_core import models as m

    engine = books.engines[0]
    with engine.begin() as conn:
        company_id = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, name, ["view", "draft"], [company_id])


def _invoice_count(books: _Books) -> int:
    """How many sales invoices these books hold (the owner reads)."""
    from erpclaw_core import door

    engine = books.engines[0]
    owner = door.person(engine, "owner")
    read = door.act(engine, "list_invoices",
                    {"customer": "Acme Corporation"}, owner, None)
    assert isinstance(read, dict) and read.get("kind") == "read", read
    return int(read["data"]["count"])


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


def _start_books(tmp_path: Path, tag: str, monkeypatch):
    """Made-up books and the books server (signed-in mode)."""
    from tests.support import chatcheck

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
    monkeypatch.setenv("ERPCLAW_TODAY", LIVE_TODAY)
    env = dict(os.environ)
    env["ERPCLAW_DATABASE_URL"] = runtime_url
    env["ERPCLAW_TODAY"] = LIVE_TODAY
    env["ERPCLAW_MAIL_DIR"] = str(mail_dir)
    env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
    env["TZ"] = "UTC"
    env.pop("ERPCLAW_BOOKS_OPEN_PAGE", None)
    env.pop("ERPCLAW_BOOKS_TOOLS", None)
    env.pop("ERPCLAW_BOOKS_TOKEN", None)
    env.pop("ERPCLAW_ALLOW_OWNER_RUNTIME", None)
    try:
        server_proc, _server_drain, public_url = chatcheck.start_books_server(env)
    except Exception:
        books.close()
        raise
    return books, public_url, server_proc


def _start_chat(tmp_path: Path, name: str, books_token: str, script: list,
                public_url: str, monkeypatch, chat_path: str):
    """One chat server (one person) with its own mock model and session."""
    from tests.support import chatdrive

    mock_server, mock_url = mock_model_mod.start(list(script))
    chat = None
    try:
        # The proxy target: trial_env copies the process environment.
        monkeypatch.setenv("ERPCLAW_BOOKS_URL", public_url)
        cfg = S.render(books_url=public_url, model="mock/mock-small",
                       mock_url=mock_url)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=public_url,
            books_token=books_token,
            books_today=LIVE_TODAY,
            trial_dir=str(tmp_path / f"trial-{name}"),
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        sid = chat.session(name, {"providerID": "mock", "id": "mock-small"})
        return chat, sid, mock_server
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
        raise


def _stop_chat(chat, mock_server) -> None:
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


def _stop_books(books, server_proc) -> None:
    from tests.support import chatcheck

    try:
        chatcheck.stop_process(server_proc)
    except Exception:
        pass
    try:
        books.close()
    except Exception:
        pass


def _books_cookies(chat_base: str, name: str, code: str) -> list[dict]:
    """Sign in through the chat's /books proxy; Playwright cookies out."""
    import urllib.error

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


def _auth_token(password: str) -> str:
    return base64.b64encode(f"opencode:{password}".encode()).decode()


def _session_url(chat, sid: str) -> str:
    """The web app's session address with this run's password as auth token."""
    base = chat._base_url
    password = chat._password
    assert base and password, "the chat is not started"
    key = base64.urlsafe_b64encode(base.encode()).decode().rstrip("=")
    token = _auth_token(password)
    return f"{base}/server/{key}/session/{sid}?auth_token={urllib.parse.quote(token)}"


def _inbox_url(chat) -> str:
    """The web app's inbox address with this run's password as auth token."""
    base = chat._base_url
    password = chat._password
    assert base and password, "the chat is not started"
    token = _auth_token(password)
    return f"{base}/inbox?auth_token={urllib.parse.quote(token)}"


def _chromium_exe() -> str:
    override = os.environ.get("INBOX_CHROMIUM")
    if override:
        if Path(override).is_file():
            return override
        pytest.skip(f"INBOX_CHROMIUM is not a file: {override}")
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
    work = tmp_path / "inbox-browser"
    work.mkdir(exist_ok=True)
    link = work / "node_modules"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(mods)
    return work


BROWSER_SCRIPT = r"""
// Live check: two browser contexts, one per person. Context 1 opens
// the chat session, context 2 the inbox. Reads env (INBOX_MODE,
// INBOX_SESSION_URL, INBOX_INBOX_URL, INBOX_SESSION_COOKIES,
// INBOX_INBOX_COOKIES, INBOX_EXE) and prints "INBOX-RESULT {...}".
import { chromium } from "@playwright/test"

const mode = process.env.INBOX_MODE ?? ""
const sessionUrl = process.env.INBOX_SESSION_URL ?? ""
const inboxUrl = process.env.INBOX_INBOX_URL ?? ""
const sessionCookies = JSON.parse(process.env.INBOX_SESSION_COOKIES ?? "[]")
const inboxCookies = JSON.parse(process.env.INBOX_INBOX_COOKIES ?? "[]")
const exe = process.env.INBOX_EXE ?? ""

async function cardTexts(page: any) {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-component="erpclaw-books-card"]')).map((node) => ({
      state: (node as HTMLElement).getAttribute("data-state") ?? "",
      text: (((node as HTMLElement).innerText ?? "") as string).slice(0, 6000),
      buttons: Array.from(node.querySelectorAll("button")).map((b) => (((b as HTMLElement).innerText ?? "") as string).trim()),
    })),
  )
}

async function doneLines(page: any) {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-slot="books-inbox-done-line"]')).map((node) =>
      (((node as HTMLElement).innerText ?? "") as string).slice(0, 1000),
    ),
  )
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker: the pin's own browser tests block them
    // (packages/app/e2e/regression/home.spec.ts), and the /sw.js fetch at
    // start otherwise fails now and then on a loaded machine, which the
    // pageerror check below would blame on the inbox. Nothing under test
    // uses the worker: the books calls are plain fetches.
    const ctx1 = await browser.newContext({ serviceWorkers: "block" })
    if (sessionCookies.length > 0) await ctx1.addCookies(sessionCookies)
    const ctx2 = await browser.newContext({ serviceWorkers: "block" })
    if (inboxCookies.length > 0) await ctx2.addCookies(inboxCookies)
    const page1 = await ctx1.newPage()
    const page2 = await ctx2.newPage()
    const pageerrors: string[] = []
    page1.on("pageerror", (error) => pageerrors.push("p1:" + String(error).slice(0, 500)))
    page2.on("pageerror", (error) => pageerrors.push("p2:" + String(error).slice(0, 500)))
    const requests1: string[] = []
    const requests2: string[] = []
    page1.on("request", (req) => requests1.push(`${req.method()} ${req.url()}`))
    page2.on("request", (req) => requests2.push(`${req.method()} ${req.url()}`))
    // Every answer of the run with its status ("METHOD URL -> STATUS"), so
    // the test sees any call that the chat server refuses, with its status.
    const responses1: string[] = []
    const responses2: string[] = []
    page1.on("response", (res) => responses1.push(`${res.request().method()} ${res.url()} -> ${res.status()}`))
    page2.on("response", (res) => responses2.push(`${res.request().method()} ${res.url()} -> ${res.status()}`))
    const result: Record<string, unknown> = { ok: true, mode, pageerrors }

    if (mode === "phase1") {
      // The first person asked for a change another must approve: the chat
      // shows "Waits for another person". Books tools stand on their own
      // rows: the card shows at the conversation level with no click.
      await page1.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
      const waits = page1.locator('[data-component="erpclaw-books-result"][data-kind="card_waits"]').first()
      await waits.waitFor({ timeout: 90000 })
      await waits.scrollIntoViewIfNeeded({ timeout: 10000 })
      result.waitsForText = ((await waits.innerText().catch(() => "")) as string).slice(0, 1000)
      result.waitsForSeen = ((result.waitsForText as string).includes("Waits for another person"))
      // The second person approves from the inbox in the same window.
      await page2.goto(inboxUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
      await page2.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
      // The card's frame draws "Loading the card…" until its own GET
      // answers; read it once that line is gone (drawn or failed), never
      // in between (on a loaded machine the GET takes a while).
      await page2
        .waitForFunction(
          () => {
            const card = document.querySelector('[data-component="erpclaw-books-card"]')
            return card !== null && card.querySelector('[data-slot="books-card-loading"]') === null
          },
          null,
          { timeout: 30000 },
        )
        .catch(() => undefined)
      result.inboxCardsBefore = await cardTexts(page2)
      const first = page2.locator('[data-component="erpclaw-books-card"]').first()
      await first.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await first.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "You said yes" })
      await settled.waitFor({ timeout: 30000 })
      result.inboxStateText = await settled.innerText().catch(() => "")
      // The list updates by poll: the settled card joins Done today.
      // Nothing but the list's poll changes the groups (the page is not
      // loaded again), so wait for that, at the earliest on the next tick
      // (3 s), at most 30 s. The card answered here stays drawn with its
      // line.
      await page2
        .waitForFunction(
          () => document.querySelectorAll('[data-slot="books-inbox-done-line"]').length > 0,
          null,
          { timeout: 30000 },
        )
        .catch(() => undefined)
      result.inboxCardsAfter = await cardTexts(page2)
      result.inboxDoneLines = await doneLines(page2)
      result.inboxHeadings = await page2.evaluate(() => ({
        waiting: document.querySelector('[data-slot="books-inbox-waiting-title"]')?.textContent ?? "",
        done: document.querySelector('[data-slot="books-inbox-done-title"]')?.textContent ?? "",
      }))
    } else if (mode === "phase2") {
      // The asker can approve: the chat shows the dock card.
      await page1.goto(sessionUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
      await page1.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
      const chat = page1.locator('[data-component="erpclaw-books-card"]').first()
      await chat.locator('[data-slot="books-card-pill"]', { hasText: "Needs your OK" }).waitFor({ timeout: 30000 })
      result.sawWaiting = true
      // Another window approves from the inbox; the card in the chat
      // settles through the books server's completion notice (the card's poll
      // and the notice): the dock draws the posted card, then closes.
      await page2.goto(inboxUrl, { waitUntil: "domcontentloaded", timeout: 60000 })
      await page2.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
      const first = page2.locator('[data-component="erpclaw-books-card"]').first()
      await first.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await first.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "You said yes" })
      await settled.waitFor({ timeout: 30000 })
      result.inboxStateText = await settled.innerText().catch(() => "")
      let sawPosted = false
      let cardGone = false
      for (let i = 0; i < 120; i++) {
        const cards = await cardTexts(page1)
        if (cards.some((card: any) => (card.text as string).includes("You said yes"))) {
          sawPosted = true
          break
        }
        if (cards.length === 0) {
          cardGone = true
          break
        }
        await page1.waitForTimeout(250)
      }
      result.sawPosted = sawPosted
      result.cardGone = cardGone
    } else {
      throw new Error(`unknown mode: ${mode}`)
    }
    result.requests1 = requests1.slice(0, 3000)
    result.requests2 = requests2.slice(0, 3000)
    result.responses1 = responses1.slice(0, 3000)
    result.responses2 = responses2.slice(0, 3000)
    result.bodyText1 = ((await page1.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 30000)
    result.bodyText2 = ((await page2.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 30000)
    console.log("INBOX-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("INBOX-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, mode: str, session_url: str, inbox_url: str,
                 session_cookies: list[dict], inbox_cookies: list[dict]) -> dict:
    bun = _resolve_bun()
    script = work / "live.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["INBOX_MODE"] = mode
    env["INBOX_SESSION_URL"] = session_url
    env["INBOX_INBOX_URL"] = inbox_url
    env["INBOX_SESSION_COOKIES"] = json.dumps(session_cookies)
    env["INBOX_INBOX_COOKIES"] = json.dumps(inbox_cookies)
    env["INBOX_EXE"] = _chromium_exe()
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("INBOX-RESULT "):] for line in out.splitlines()
             if line.startswith("INBOX-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _assert_nothing_refused(seen: dict) -> None:
    """Every answer of the run (both pages) came with a status, and none is
    the chat server's refusal (a 403 for a route off its allow list):
    the inbox needs no route that the chat server refuses."""
    answers = list(seen.get("responses1", [])) + list(seen.get("responses2", []))
    assert answers, "the browser recorded no answer at all"
    inbox = [entry for entry in seen.get("responses2", []) if "/books/api/waiting" in entry]
    assert inbox, "the inbox page made no waiting-list call"
    refused = [entry for entry in answers if entry.endswith(" -> 403")]
    assert refused == [], refused


def _wait_for_form(chat, timeout: float = 120) -> dict:
    from tests.support import chatcheck

    form = chatcheck.wait_for_form(chat, set(), timeout)
    assert form, "no approval form appeared for the change"
    return form


def test_live_waits_for_and_inbox_approval_settles_via_status(tmp_path, monkeypatch):
    """Ana asks for a change only the owner may approve: she sees "Waits
    for another person"; the owner approves from the inbox; Ana's follow-up
    status settles posted in her chat. The inbox shows both groups and
    updates by poll."""
    chat_path = _resolve_chat_binary()
    books, public_url, server_proc = _start_books(tmp_path, "waitsfor", monkeypatch)
    _add_bookkeeper(books)
    ana_token = books.token_for("Ana")
    chat_ana = chat_owner = None
    mock_ana = mock_owner = None
    try:
        chat_ana, sid_ana, mock_ana = _start_chat(
            tmp_path, "ana", ana_token, [
                {"call": {"name": "books_create_invoice",
                          "arguments": dict(INVOICE_FIELDS)}},
                {"text": ""},
                {"call": {"name": "books_get_approval_status", "arguments": {}}},
                {"text": ""},
            ], public_url, monkeypatch, chat_path)
        chat_owner, _sid_owner, mock_owner = _start_chat(
            tmp_path, "owner", books.token, [{"text": ""}],
            public_url, monkeypatch, chat_path)
        chat_ana.prompt(sid_ana, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        assert chat_ana.wait_idle(sid_ana, 120), "Ana's turn did not end"
        parts = _tool_parts(chat_ana.raw_messages(sid_ana))
        waits = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_create_invoice"]
        assert len(waits) == 1, parts
        assert waits[0]["kind"] == "card_waits", waits[0]
        assert waits[0]["waits_for"] == "another person", waits[0]

        owner_cookies = _books_cookies(chat_owner._base_url, "owner",
                                       _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), "phase1",
                            _session_url(chat_ana, sid_ana),
                            _inbox_url(chat_owner), [], owner_cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        _assert_nothing_refused(seen)
        assert seen.get("waitsForSeen") is True, seen
        # The inbox drew the waiting card with the card's draw and buttons.
        before = seen.get("inboxCardsBefore", [])
        assert len(before) == 1, before
        assert before[0]["state"] == "waits", before
        assert "Needs your OK" in before[0]["text"], before
        assert "Yes, go ahead" in before[0]["buttons"], before
        assert "Acme Corporation" in before[0]["text"], before
        assert "You said yes" in (seen.get("inboxStateText") or ""), seen
        # Both groups, and the list updated by poll: the settled card joined
        # Done today. The card answered here stays drawn, settled, with its
        # line and no buttons, also after the list
        # dropped it from the waiting group.
        headings = seen.get("inboxHeadings", {})
        assert headings.get("waiting") == "Waiting for your OK", headings
        assert headings.get("done") == "Done today", headings
        after = seen.get("inboxCardsAfter", [])
        assert len(after) == 1, after
        assert after[0]["state"] == "posted", after
        assert "You said yes" in after[0]["text"], after
        assert after[0]["buttons"] == [], after
        done = seen.get("inboxDoneLines", [])
        assert len(done) == 1, done
        # The title, the state and the time (prepared_at is wall-clock, so
        # no test scores its value, only that a stamp is there).
        assert " — Done (" in done[0] and done[0].endswith(")"), done
        assert "sales invoice" in done[0], done

        # Ana's card settles in her chat: the status now carries posted.
        chat_ana.prompt(sid_ana, "Did the invoice post? Check the status.")
        assert chat_ana.wait_idle(sid_ana, 120), "the status turn did not end"
        again = _tool_parts(chat_ana.raw_messages(sid_ana))
        status = [json.loads(part["text"]) for part in again
                  if part["name"] == "books_get_approval_status"]
        assert len(status) == 1, again
        assert status[0]["kind"] == "card_status", status[0]
        assert status[0]["status"] == "answered", status[0]
        assert status[0]["outcome"]["kind"] == "posted", status[0]
        assert _invoice_count(books) == 1
    finally:
        _stop_chat(chat_ana, mock_ana) if mock_ana else None
        _stop_chat(chat_owner, mock_owner) if mock_owner else None
        _stop_books(books, server_proc)


def test_live_dock_card_settles_when_the_inbox_approves(tmp_path, monkeypatch):
    """The asker can approve: the chat shows the dock card; another window
    approves from the inbox; the card in the chat settles through the books
    server's completion notice (the card's poll and the notice)."""
    chat_path = _resolve_chat_binary()
    books, public_url, server_proc = _start_books(tmp_path, "settle", monkeypatch)
    chat = mock = None
    try:
        chat, sid, mock = _start_chat(
            tmp_path, "owner", books.token, [
                {"call": {"name": "books_create_invoice",
                          "arguments": dict(INVOICE_FIELDS)}},
                {"text": ""},
            ], public_url, monkeypatch, chat_path)
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        from tests.support import pageclient
        assert pageclient.token_from_link(form["url"])
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), "phase2",
                            _session_url(chat, sid), _inbox_url(chat),
                            cookies, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        _assert_nothing_refused(seen)
        assert seen.get("sawWaiting") is True, seen
        assert "You said yes" in (seen.get("inboxStateText") or ""), seen
        # The dock drew the posted card, then closed on the notice (either
        # sighting proves the settle; the tool result below proves it too).
        assert seen.get("sawPosted") or seen.get("cardGone"), seen
        assert chat.wait_idle(sid, 120), "the turn did not end after the inbox Yes"
        parts = _tool_parts(chat.raw_messages(sid))
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"]
        assert len(posted) == 1, parts
        assert posted[0]["kind"] == "posted", posted[0]
        assert _invoice_count(books) == 1
    finally:
        _stop_chat(chat, mock) if mock else None
        _stop_books(books, server_proc)


def test_live_leak_check_over_an_inbox_run(tmp_path, monkeypatch):
    """The token is in no request except the books card calls, in no chat
    log line, in no message to the model (no link either), in no chat text
    and in no export of the session."""
    from tests.support import pageclient

    chat_path = _resolve_chat_binary()
    books, public_url, server_proc = _start_books(tmp_path, "leak", monkeypatch)
    chat = mock_server = None
    try:
        chat, sid, mock_server = _start_chat(
            tmp_path, "owner", books.token, [
                {"call": {"name": "books_create_invoice",
                          "arguments": dict(INVOICE_FIELDS)}},
                {"text": ""},
            ], public_url, monkeypatch, chat_path)
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        page_token = pageclient.token_from_link(form["url"])
        assert page_token and len(page_token) > 20
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), "phase2",
                            _session_url(chat, sid), _inbox_url(chat),
                            cookies, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        _assert_nothing_refused(seen)
        assert seen.get("sawWaiting") is True, seen
        assert "You said yes" in (seen.get("inboxStateText") or ""), seen
        assert seen.get("sawPosted") or seen.get("cardGone"), seen
        assert chat.wait_idle(sid, 120), "the turn did not end"

        # 1. Requests on both pages: the token only in the books card calls.
        chat_origin = chat._base_url
        books_card_prefixes = (
            f"GET {chat_origin}/books/api/cards/",
            f"POST {chat_origin}/books/api/cards/",
        )
        requests = list(seen.get("requests1", [])) + list(seen.get("requests2", []))
        requests += list(seen.get("responses1", [])) + list(seen.get("responses2", []))
        for entry in requests:
            if page_token in entry:
                assert entry.startswith(books_card_prefixes), entry
        assert any(page_token in entry for entry in requests), \
            "the browser made no books card call at all"
        # The waiting-list fetch itself carries no token.
        for entry in requests:
            if "/books/api/waiting" in entry:
                assert page_token not in entry, entry

        # 2. No log line of the chat server holds the token.
        drain = chat._drain.text() if chat._drain is not None else ""
        assert page_token not in drain

        # 3. No message to the stand-in model holds the token or the link.
        with mock_server.lock:
            mock_text = json.dumps(mock_server.requests)
        assert page_token not in mock_text
        assert "/a/" not in mock_text, mock_text[:500]
        assert public_url not in mock_text

        # 4. No chat text holds the token or the link.
        raw = chat.raw_messages(sid)
        chat_text = json.dumps(raw)
        assert page_token not in chat_text
        assert "/a/" not in chat_text
        for message in chat.messages(sid):
            assert page_token not in json.dumps(message)
        for key in ("bodyText1", "bodyText2"):
            body_text = seen.get(key) or ""
            assert page_token not in body_text, key
            assert "/a/" not in body_text, key

        # 5. No export of the session holds the token or the link.
        status, info = chat._request("GET", f"/api/session/{sid}", sid=sid)
        assert status == 200, status
        status, listed = chat._request("GET", f"/api/session/{sid}/message", sid=sid)
        assert status == 200, status
        export_text = json.dumps({"info": info, "messages": listed})
        assert page_token not in export_text
        assert "/a/" not in export_text
    finally:
        _stop_chat(chat, mock_server) if mock_server else None
        _stop_books(books, server_proc)
