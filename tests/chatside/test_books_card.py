"""The card inside the chat, with Yes, No and Change sent straight to the books server.

Trust rules 1 to 3 are this part's core. For a books card (the approval's shape) the
dock reads the token from the form's URL in memory only and fetches
``GET /books/api/cards/{token}`` through the one-origin proxy, draws the card from
that JSON only (Company first, rows, warnings, Show
details, question, No, Change something, Yes, countdown), and answers by
direct POST with the card's version and the csrf header. Never through a
tool call. While the card waits it polls every 5 seconds; the poll ends
when the card leaves waits, 30 seconds after the countdown, or when the
dock closes. A 401 shows the sign-in card (the sign-in stub here); 404, 403 and
400 each show their state line with no token.

Static checks and the ``bun`` suite beside ``books-card.ts`` run on a copy
of the pinned source with every patch applied in name order. Live checks
need ``ERPCLAW_CHAT_PATH`` (the built program): with the stand-in model
and made-up books, Yes posts, No declines, Change returns the note,
expiry shows too old, a replaced card shows replaced with the new card
from its own form, a person who may not approve sees no buttons, and a
wrong csrf shows the 403 state with the books unchanged. A leak check
over a whole live run proves the token is nowhere but the books calls.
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

PATCH = REPO / "chatside" / "patches" / "10-erpclaw-books-card.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"

BOOKS_CARD = "packages/app/src/session/requests/books-card.ts"
BOOKS_TEST = "packages/app/src/session/requests/books-card.test.ts"
BOOKS_SIGN_IN = "packages/app/src/session/requests/books-sign-in.ts"
DOCK = "packages/app/src/session/requests/session-elicitation-dock.tsx"
CONTROLLER = "packages/app/src/session/requests/elicitation-controller.ts"

EXPECTED_BUN_PASS = 29

SIGN_IN_EXACT = (
    "// The books sign-in card. The card change writes this file exactly as it is here; "
    "the sign-in change replaces its body.\n"
    "export type BooksFetch = (path: string, init?: RequestInit) => Promise<Response>\n"
    "export type BooksSignIn = { show(fetchBooks: BooksFetch): Promise<boolean>; "
    "signOut(fetchBooks: BooksFetch): Promise<void> }\n"
    "export const booksSignIn: BooksSignIn = { show: async () => false, signOut: async () => {} }\n"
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
    pytest.skip("bun is missing: the books-card bun test needs it")


def test_patch_exists_and_names_the_books_card_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name == "10-erpclaw-books-card.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in ("books-card.ts", "books-card.test.ts", "books-sign-in.ts",
                 "session-elicitation-dock.tsx", "elicitation-controller.ts"):
        assert name in r.stdout, r.stdout
    # This part touches the dock folder only: no books server, no engine,
    # no CLI proxy, and no change to the approval detect it builds on.
    assert "packages/cli" not in r.stdout, r.stdout
    assert "books-approval" not in r.stdout, r.stdout
    files = [line.strip().split("|")[0].strip()
             for line in r.stdout.splitlines() if "|" in line]
    assert len(files) == 5, files
    for name in files:
        # git shortens long names with "..."; the tail still names the folder.
        assert "session/requests/" in name, name


def test_patches_readme_names_the_new_patch_in_order():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text
    # Main lists 12 before 09 (the proxy merged before the approval); only the 10 line is
    # ours to place, after the 09 line it builds on.
    before = text.index("09-erpclaw-books-approval.patch")
    here = text.index(PATCH.name)
    assert before < here, "patch 10 must sit after 09"


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-card-clean") / "src"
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
    dst = tmp_path_factory.mktemp("opencode-card-patched") / "src"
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


def test_pin_knows_no_books_card(clean_tree):
    for rel in (BOOKS_CARD, BOOKS_TEST, BOOKS_SIGN_IN):
        assert not (clean_tree / rel).exists(), rel
    dock = (clean_tree / DOCK).read_text(encoding="utf-8")
    assert "books-card" not in dock
    assert "BooksCardPanel" not in dock
    controller = (clean_tree / CONTROLLER).read_text(encoding="utf-8")
    assert "books-card" not in controller


@pytest.fixture(scope="module")
def patched_tree_through_10(tmp_path_factory):
    """Tree at patches 01 to 10: patch 14 replaces the sign-in stub later."""
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-card-patched-10") / "src"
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
    patches = [p for p in patches if p.name <= PATCH.name]
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def test_sign_in_file_is_exact_character_for_character(patched_tree_through_10):
    """The sign-in change replaces this file's body later and keeps every name and type."""
    text = (patched_tree_through_10 / BOOKS_SIGN_IN).read_text(encoding="utf-8")
    assert text == SIGN_IN_EXACT, f"the sign-in stub differs:\n{text!r}"


def test_patched_source_holds_the_fetch_layer_and_the_store(patched_tree_through_10):
    src = (patched_tree_through_10 / BOOKS_CARD).read_text(encoding="utf-8")
    for part in ("export function booksFetch", "export function booksCardToken",
                 "export function createBooksCard", "export function booksCsrf",
                 "export function booksRowsFirstCompany", "export function booksNoteError",
                 "export function booksCountdownText", "export function booksPill",
                 "export function booksStateLine", "BOOKS_CARD_POLL_MS = 5000",
                 "BOOKS_CARD_GRACE_SEC = 30", "BOOKS_CARD_CHAIN_MS = 150",
                 "BOOKS_CARD_CHANGED_LINE",
                 "BOOKS_CARD_UNKNOWN_LINE", "BOOKS_CARD_REFUSED_LINE",
                 "BOOKS_CARD_SIGN_IN_LINE", '"/books/"', '"x-csrf"',
                 "application/json", "booksSignIn"):
        assert part in src, part
    # Every books request goes through the one layer: no raw fetch() for a
    # books path elsewhere in the module.
    assert src.count("fetch(") == 1, src.count("fetch(")
    assert (patched_tree_through_10 / BOOKS_TEST).is_file()


def test_patched_dock_draws_the_card_from_the_servers_json(patched_tree_through_10):
    dock = (patched_tree_through_10 / DOCK).read_text(encoding="utf-8")
    for part in ('from "./books-card"', "BooksCardPanel", "erpclaw-books-card",
                 "books-card-yes", "books-card-no", "books-card-change-open",
                 "books-card-note", "books-card-change-send", "books-card-pill",
                 "books-card-rows", "books-card-warnings", "books-card-details",
                 "books-card-question", "books-card-state", "books-card-foot",
                 "books-card-error", "books-card-notice", "books-card-result",
                 "books-card-number", "Show details", "What the books get",
                 "Filled in for you", "Prepared by", "Yes, go ahead",
                 "Change something", "BOOKS_CARD_QUESTION", "booksStateLine",
                 "booksRowsFirstCompany", "New ledger rows",
                 "form.replied", "form.cancelled", "store.refresh()"):
        assert part in dock, part
    # The token never renders: the panel takes the request, never a URL,
    # and no token-named attribute or interpolation exists.
    assert "data-token" not in dock
    assert "token}" not in dock
    assert "{token" not in dock
    # The approval's guards stay (pinned on this same tree).
    assert "if (!isBooksCard()) dock.reply()" in dock
    assert "booksApprovalLine(external().url)" in dock
    assert dock.count("external().url") == 3, dock.count("external().url")


def test_patched_controller_blocks_the_generic_draft_for_books(patched_tree_through_10):
    controller = (patched_tree_through_10 / CONTROLLER).read_text(encoding="utf-8")
    assert "a books card has its own inputs" in controller
    assert "isBooksApproval(untrack(input.request))" in controller
    lowered = controller.lower()
    assert "csrf" not in lowered
    assert "version" not in lowered


def test_bun_token_version_csrf_note_company_fresh_409_poll_401_errors(patched_tree):
    """The bun suite beside books-card.ts, on the patched tree.

    One behaviour each: the token parse (only the approval's shape);
    the version and the csrf header of each answer; the note length (0
    and 501 refused, 1 and 500 sent); the Company row first; the fresh
    card with its line; the 409 with a refetch; the poll's interval and
    each of its ends; the expiry chain at zero seconds (on its pace
    ahead of the 5s tick, none while seconds remain, none past the
    grace); the 401 sign-in; and the 404, 403 and 400 lines.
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
        [bun, "test", "--conditions=solid", "--isolate",
         "--preload", "../ui/test/solid-jsx.ts",
         "--preload", "./happydom.ts",
         "./src/session/requests/books-card.test.ts"],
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
# Live: the built program draws the card in the dock and answers straight
# to the books server, with the stand-in model and made-up books.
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

CHANGE_NOTE = "make it 3, please"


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
        self.db = _check_db_name(f"card_{tag}_{secrets.token_hex(4)}")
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


def _start_world(tmp_path: Path, tag: str, script: list, monkeypatch,
                 *, short_validity: bool = False):
    """Made-up books, the books server (signed-in mode), the mock model and
    the chat with the proxy target. Returns (books, chat, sid,
    mock_server, public_url, server_proc). The caller stops them."""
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
    if short_validity:
        # The expiry live test cannot wait 10 minutes: this server only
        # starts with 25-second cards, via a test-only sitecustomize that
        # refuses to start when the patch does not apply.
        site_dir = tmp_path / "short-site"
        site_dir.mkdir(exist_ok=True)
        (site_dir / "sitecustomize.py").write_text(
            "import datetime\n"
            "import erpclaw_core.approvals as approvals\n"
            "approvals.VALID_FOR = datetime.timedelta(seconds=25)\n",
            encoding="utf-8")
        env["PYTHONPATH"] = str(site_dir) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        server_proc, _server_drain, public_url = chatcheck.start_books_server(env)
    except Exception:
        books.close()
        raise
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


def _session_url(chat, sid: str) -> str:
    """The web app's session address with this run's password as auth token."""
    base = chat._base_url
    password = chat._password
    assert base and password, "the chat is not started"
    key = base64.urlsafe_b64encode(base.encode()).decode().rstrip("=")
    token = base64.b64encode(f"opencode:{password}".encode()).decode()
    return f"{base}/server/{key}/session/{sid}?auth_token={urllib.parse.quote(token)}"


def _chromium_exe() -> str:
    override = os.environ.get("CARD_CHROMIUM")
    if override:
        if Path(override).is_file():
            return override
        pytest.skip(f"CARD_CHROMIUM is not a file: {override}")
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
    work = tmp_path / "card-browser"
    work.mkdir(exist_ok=True)
    link = work / "node_modules"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(mods)
    return work


BROWSER_SCRIPT = r"""
// Live check: the served web app draws the books card in the dock
// and answers straight to the books server. Reads env (CARD_URL, CARD_EXE,
// CARD_MODE, CARD_EXPECT, CARD_COOKIES) and prints "CARD-RESULT {...}".
import { chromium } from "@playwright/test"

const url = process.env.CARD_URL ?? ""
const exe = process.env.CARD_EXE ?? ""
const mode = process.env.CARD_MODE ?? ""
const expected = JSON.parse(process.env.CARD_EXPECT ?? "{}")
const cookies = JSON.parse(process.env.CARD_COOKIES ?? "[]")

async function cardTexts(page: any) {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-component="erpclaw-books-card"]')).map((node) => ({
      state: (node as HTMLElement).getAttribute("data-state") ?? "",
      text: (((node as HTMLElement).innerText ?? "") as string).slice(0, 6000),
      buttons: Array.from(node.querySelectorAll("button")).map((b) => (((b as HTMLElement).innerText ?? "") as string).trim()),
    })),
  )
}

async function main() {
  const browser = await chromium.launch({ executablePath: exe })
  try {
    // No service worker: the pin's own browser tests block them
    // (packages/app/e2e/regression/home.spec.ts), and the /sw.js fetch at
    // start otherwise fails now and then on a loaded machine, which the
    // pageerror check below would blame on the card. Nothing under test
    // uses the worker: the books calls are plain fetches.
    const context = await browser.newContext({ serviceWorkers: "block" })
    if (cookies.length > 0) await context.addCookies(cookies)
    const page = await context.newPage()
    const pageerrors: string[] = []
    page.on("pageerror", (error) => pageerrors.push(String(error).slice(0, 500)))
    const requests: string[] = []
    page.on("request", (req) => {
      if (mode === "leak") requests.push(`${req.method()} ${req.url()}`)
    })
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    await page.waitForSelector('[data-component="erpclaw-books-card"]', { timeout: 90000 })
    const result: Record<string, unknown> = { ok: true, mode, pageerrors }
    const first = page.locator('[data-component="erpclaw-books-card"]').first()
    if (mode === "yes" || mode === "leak") {
      await first.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await first.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "You said yes" })
      await settled.waitFor({ timeout: 30000 })
      result.stateText = await settled.innerText().catch(() => "")
      result.number = await first.locator('[data-slot="books-card-number"]').innerText().catch(() => "")
      result.cards = await cardTexts(page)
    } else if (mode === "no") {
      await first.locator('[data-slot="books-card-no"]').waitFor({ timeout: 30000 })
      await first.locator('[data-slot="books-card-no"]').click({ timeout: 10000 })
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "You said no" })
      await settled.waitFor({ timeout: 30000 })
      result.stateText = await settled.innerText().catch(() => "")
      result.cards = await cardTexts(page)
    } else if (mode === "change") {
      await first.locator('[data-slot="books-card-change-open"]').waitFor({ timeout: 30000 })
      await first.locator('[data-slot="books-card-change-open"]').click({ timeout: 10000 })
      await first.locator('[data-slot="books-card-note"]').fill(expected.note ?? "", { timeout: 10000 })
      await first.locator('[data-slot="books-card-change-send"]').click({ timeout: 10000 })
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "asked for a change" })
      await settled.waitFor({ timeout: 30000 })
      result.stateText = await settled.innerText().catch(() => "")
      result.noteText = await first.locator('[data-slot="books-card-note-text"]').innerText().catch(() => "")
      result.cards = await cardTexts(page)
    } else if (mode === "expire") {
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "This card expired" })
      await settled.waitFor({ timeout: 150000 })
      // The form settles at once after expiry and the dock closes: record
      // the sighting itself, then capture what is still there.
      result.sawTooOld = true
      result.stateText = await settled.innerText().catch(() => "")
      result.cards = await cardTexts(page)
    } else if (mode === "answer-replaced") {
      await first.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await first.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "replaced this one" })
      await settled.waitFor({ timeout: 30000 })
      result.stateText = await settled.innerText().catch(() => "")
      result.cards = await cardTexts(page)
    } else if (mode === "check-new") {
      await page.waitForTimeout(3000)
      result.cards = await cardTexts(page)
    } else if (mode === "nobuttons") {
      const settled = first.locator('[data-slot="books-card-state"]', { hasText: "another person must approve" })
      await settled.waitFor({ timeout: 30000 })
      result.stateText = await settled.innerText().catch(() => "")
      result.yesCount = await first.locator('[data-slot="books-card-yes"]').count()
      result.noCount = await first.locator('[data-slot="books-card-no"]').count()
      result.changeCount = await first.locator('[data-slot="books-card-change-open"]').count()
      result.cards = await cardTexts(page)
    } else if (mode === "wrongcsrf") {
      await first.locator('[data-slot="books-card-yes"]').waitFor({ timeout: 30000 })
      await page.evaluate(() => {
        document.cookie = "erpclaw_csrf=wrong"
      })
      await first.locator('[data-slot="books-card-yes"]').click({ timeout: 10000 })
      const failed = first.locator('[data-slot="books-card-error"]', { hasText: "refused" })
      await failed.waitFor({ timeout: 30000 })
      result.stateText = await failed.innerText().catch(() => "")
      result.cards = await cardTexts(page)
    } else {
      throw new Error(`unknown mode: ${mode}`)
    }
    if (mode === "leak") {
      result.requests = requests.slice(0, 3000)
      result.bodyText = ((await page.evaluate(() => document.body?.innerText ?? "")) as string).slice(0, 30000)
    }
    console.log("CARD-RESULT " + JSON.stringify(result))
  } finally {
    await browser.close()
  }
}

main().catch((error) => {
  console.log("CARD-RESULT " + JSON.stringify({ ok: false, error: String(error?.stack ?? error).slice(0, 3000) }))
  process.exit(1)
})
"""


def _run_browser(work: Path, url: str, mode: str, expected: dict,
                 cookies: list[dict]) -> dict:
    bun = _resolve_bun()
    script = work / "live.ts"
    script.write_text(BROWSER_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["CARD_URL"] = url
    env["CARD_EXE"] = _chromium_exe()
    env["CARD_MODE"] = mode
    env["CARD_EXPECT"] = json.dumps(expected)
    env["CARD_COOKIES"] = json.dumps(cookies)
    r = subprocess.run([bun, "live.ts"], cwd=work, capture_output=True,
                       text=True, timeout=400, env=env)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    found = [line[len("CARD-RESULT "):] for line in out.splitlines()
             if line.startswith("CARD-RESULT ")]
    assert found, f"the browser script printed no result (exit {r.returncode}):\n{out[-3000:]}"
    data = json.loads(found[-1])
    assert data.get("ok"), f"the browser check failed: {data!r}\n{out[-3000:]}"
    return data


def _wait_for_form(chat, timeout: float = 120) -> dict:
    from tests.support import chatcheck

    form = chatcheck.wait_for_form(chat, set(), timeout)
    assert form, "no approval form appeared for the change"
    return form


def test_live_yes_posts_and_the_receipt_shows_the_document_number(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "yes", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        page_token = pageclient.token_from_link(form["url"])
        assert page_token
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "yes", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "You said yes" in (seen.get("stateText") or "")
        number = (seen.get("number") or "").strip()
        assert number.startswith("INV-2026-"), seen
        texts = [card["text"] for card in seen.get("cards", [])]
        assert any(number in text for text in texts), texts
        assert any("New ledger rows" in text for text in texts), texts
        assert any("1200" in text and "56.00" in text for text in texts), texts
        assert chat.wait_idle(sid, 120), "the turn did not end after Yes"
        parts = _tool_parts(chat.raw_messages(sid))
        posted = [json.loads(part["text"]) for part in parts
                  if part["name"] == "books_create_invoice"]
        assert len(posted) == 1, parts
        assert posted[0]["kind"] == "posted", posted[0]
        assert posted[0]["data"]["number"] == number, posted[0]
        assert _invoice_count(books) == 1
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_no_declines_and_nothing_posts(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "no", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "no", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "You said no" in (seen.get("stateText") or "")
        assert chat.wait_idle(sid, 120), "the turn did not end after No"
        parts = _tool_parts(chat.raw_messages(sid))
        declined = [json.loads(part["text"]) for part in parts
                    if part["name"] == "books_create_invoice"]
        assert len(declined) == 1, parts
        assert declined[0]["kind"] == "declined", declined[0]
        assert _invoice_count(books) == 0
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_change_returns_the_note_to_the_model(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "change", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "change", {"note": CHANGE_NOTE}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "asked for a change" in (seen.get("stateText") or "")
        assert CHANGE_NOTE in (seen.get("noteText") or ""), seen
        assert chat.wait_idle(sid, 120), "the turn did not end after Change"
        parts = _tool_parts(chat.raw_messages(sid))
        asked = [json.loads(part["text"]) for part in parts
                 if part["name"] == "books_create_invoice"]
        assert len(asked) == 1, parts
        assert asked[0]["kind"] == "change_asked", asked[0]
        assert asked[0]["note"] == CHANGE_NOTE, asked[0]
        assert _invoice_count(books) == 0
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_a_card_left_to_expire_shows_too_old(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "expire", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch, short_validity=True)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        page_token = pageclient.token_from_link(form["url"])
        assert page_token
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        # This server's cards live 25 seconds: prove it before the browser
        # waits, so a broken shortcut fails fast instead of timing out.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        jar = "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies)
        request = urllib.request.Request(
            chat._base_url + f"/books/api/cards/{page_token}",
            headers={"Cookie": jar}, method="GET")
        with opener.open(request, timeout=30) as response:
            card = json.loads(response.read().decode())
        assert card["state"] == "waits", card
        assert card["expires_in_sec"] <= 30, card
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "expire", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen.get("sawTooOld") is True, seen
        assert chat.wait_idle(sid, 120), "the turn did not end after expiry"
        parts = _tool_parts(chat.raw_messages(sid))
        old = [json.loads(part["text"]) for part in parts
               if part["name"] == "books_create_invoice"]
        assert len(old) == 1, parts
        assert old[0]["kind"] == "too_old", old[0]
        assert _invoice_count(books) == 0
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_a_replaced_card_shows_replaced_and_the_new_card_has_its_own_form(
        tmp_path, monkeypatch):
    import uuid

    from tests.support import pageclient

    from erpclaw_core import door

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "replaced", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        first_token = pageclient.token_from_link(form["url"])
        assert first_token
        # A newer card in the same conversation ends the first one in the
        # engine; the browser's Yes then meets a superseded card.
        engine = books.engines[0]
        owner = door.person(engine, "owner")
        conversation = str(uuid.uuid5(uuid.NAMESPACE_URL, "session:" + sid))
        own = str(uuid.uuid5(uuid.UUID(conversation), "person:" + str(owner["id"])))
        second = door.act(engine, "create_invoice", dict(INVOICE_FIELDS), owner, own)
        assert isinstance(second, dict) and second.get("kind") == "card", second
        assert second.get("replaces") is True, second
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        work = _browser_dir(tmp_path)
        url = _session_url(chat, sid)
        seen = _run_browser(work, url, "answer-replaced", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "replaced this one" in (seen.get("stateText") or ""), seen
        assert chat.wait_idle(sid, 120), "the first turn did not end"
        # The successor arrives as its own form: a new prompt draws a new
        # card from its own link request.
        chat.prompt(sid, "Create the invoice again, please.")
        form2 = _wait_for_form(chat)
        second_token = pageclient.token_from_link(form2["url"])
        assert second_token and second_token != first_token
        fresh_cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        new = _run_browser(work, url, "check-new", {}, fresh_cookies)
        assert new["pageerrors"] == [], new["pageerrors"]
        cards = new.get("cards", [])
        assert len(cards) >= 1, cards
        assert any(card["state"] == "waits" for card in cards), cards
        assert any("Needs your OK" in card["text"] for card in cards
                   if card["state"] == "waits"), cards
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_a_person_who_may_not_approve_sees_no_buttons(tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "nobuttons", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        _add_bookkeeper(books)
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        # The chat asked as the owner (who may approve, so a form waits),
        # but the books session belongs to Ana, who may not.
        cookies = _books_cookies(chat._base_url, "Ana", _mint_code(books, "Ana"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "nobuttons", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "another person must approve" in (seen.get("stateText") or ""), seen
        assert seen.get("yesCount") == 0, seen
        assert seen.get("noCount") == 0, seen
        assert seen.get("changeCount") == 0, seen
        assert _invoice_count(books) == 0
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_a_wrong_csrf_value_shows_the_403_state_and_the_books_do_not_change(
        tmp_path, monkeypatch):
    from tests.support import pageclient

    books, chat, sid, mock_server, _public_url, server_proc = _start_world(
        tmp_path, "wrongcsrf", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        assert pageclient.token_from_link(form["url"])
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "wrongcsrf", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "refused" in (seen.get("stateText") or "").lower(), seen
        assert "Nothing was changed" in (seen.get("stateText") or ""), seen
        assert _invoice_count(books) == 0
        # The refused answer reached no door: the card still waits.
        time.sleep(7)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        jar = "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies)
        token = pageclient.token_from_link(form["url"])
        request = urllib.request.Request(
            chat._base_url + f"/books/api/cards/{token}",
            headers={"Cookie": jar}, method="GET")
        with opener.open(request, timeout=30) as response:
            card = json.loads(response.read().decode())
        assert card["state"] == "waits", card
    finally:
        _stop_world(books, chat, mock_server, server_proc)


def test_live_leak_check_over_a_whole_run(tmp_path, monkeypatch):
    """The token is in no request except the books calls, in no chat log
    line, in no message to the model (no link either), in no chat text and
    in no export of the session."""
    from tests.support import pageclient

    books, chat, sid, mock_server, public_url, server_proc = _start_world(
        tmp_path, "leak", [
            {"call": {"name": "books_create_invoice", "arguments": dict(INVOICE_FIELDS)}},
            {"text": ""},
        ], monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = _wait_for_form(chat)
        page_token = pageclient.token_from_link(form["url"])
        assert page_token and len(page_token) > 20
        cookies = _books_cookies(chat._base_url, "owner", _mint_code(books, "owner"))
        seen = _run_browser(_browser_dir(tmp_path), _session_url(chat, sid),
                            "leak", {}, cookies)
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert "You said yes" in (seen.get("stateText") or "")
        assert chat.wait_idle(sid, 120), "the turn did not end"

        # 1. Requests: the token only in the books card calls.
        chat_origin = chat._base_url
        books_card_prefixes = (
            f"GET {chat_origin}/books/api/cards/",
            f"POST {chat_origin}/books/api/cards/",
        )
        for entry in seen.get("requests", []):
            if page_token in entry:
                assert entry.startswith(books_card_prefixes), entry
        assert any(page_token in entry for entry in seen.get("requests", [])), \
            "the browser made no books card call at all"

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
        body_text = seen.get("bodyText") or ""
        assert page_token not in body_text
        assert "/a/" not in body_text

        # 5. No export of the session holds the token or the link.
        status, info = chat._request("GET", f"/api/session/{sid}", sid=sid)
        assert status == 200, status
        status, listed = chat._request("GET", f"/api/session/{sid}/message", sid=sid)
        assert status == 200, status
        export_text = json.dumps({"info": info, "messages": listed})
        assert page_token not in export_text
        assert "/a/" not in export_text
    finally:
        _stop_world(books, chat, mock_server, server_proc)


