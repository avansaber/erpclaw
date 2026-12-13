"""`erpclaw run` and the full-screen chat with the books.

`run` ends 0 after a plain answer: the allow list refuses the background job
list in every mode (its log line names the check `route`), so the run reads no
job list. A books card in `run` waits for the person: the run's own server
shows no card form, so the books server answers that the card waits for "you"
with the link of its page, and `run` prints that link and ends 0. That card
lives 24 hours, the life of a card that waits. Nothing is cancelled and nothing
posts by itself; a Yes on the page posts.

The full-screen chat is driven in a pseudo-terminal. It sends no shell
environment (the allow list refuses that route in every mode, check `route`),
so a new session is set up and its turns reach the model: a plain answer shows
on the screen, and a books card waits on its page until a Yes there posts.

Static checks read the new patch. Live checks need ``ERPCLAW_CHAT_PATH`` (the
built chat program) and use loopback stand-ins only, as
``test_no_outside_calls.py`` does; the card checks also need the books server
and PostgreSQL, with made-up books.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH_NAME = "erpclaw-run-card-link.patch"
README = PATCHES / "README.md"
RUN_TIMEOUT = 240


def _patch() -> Path:
    found = sorted(PATCHES.glob(f"*-{PATCH_NAME}"))
    assert len(found) == 1, f"one patch named *-{PATCH_NAME} expected: {found}"
    return found[0]


def _resolve_chat_binary() -> str:
    path = os.environ.get("ERPCLAW_CHAT_PATH")
    if not path:
        pytest.skip("ERPCLAW_CHAT_PATH is not set: the live checks need the built chat program")
    if not Path(path).is_file():
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {path}")
    return path


def _run_env(trial: Path, token: str) -> tuple[dict, Path]:
    env = S.trial_env(str(trial), keep_keys=())
    work = trial / "work"
    work.mkdir(parents=True, exist_ok=True)
    env["ERPCLAW_BOOKS_TOKEN"] = token
    env["ERPCLAW_TODAY"] = "2026-11-22"
    env["TZ"] = "UTC"
    env["PWD"] = str(work)
    # The run's own server writes its log lines (the allow list's refusals) to standard error.
    env["OPENCODE_PRINT_LOGS"] = "1"
    return env, work


def _run(chat_path: str, env: dict, work: Path, question: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [chat_path, "run", "--standalone", question],
        env=env, cwd=str(work), capture_output=True, text=True, timeout=RUN_TIMEOUT)


# ---------------------------------------------------------------------------
# Static: the patch and its README line
# ---------------------------------------------------------------------------

def test_patch_exists_and_readme_names_it():
    patch = _patch()
    text = README.read_text(encoding="utf-8")
    assert f"- {patch.name}:" in text, text[-2000:]


def test_the_run_reads_no_job_list():
    added = [line[1:] for line in _patch().read_text(encoding="utf-8").splitlines()
             if line.startswith("+") and not line.startswith("+++")]
    assert not any("experimental.job" in line for line in added), added


# ---------------------------------------------------------------------------
# 1. A plain question through `run`
# ---------------------------------------------------------------------------

def test_run_ends_zero_after_a_plain_answer(tmp_path):
    """One question through `run`: the answer prints and the exit is 0, and no
    allow-list refusal of the job list is logged."""
    chat_path = _resolve_chat_binary()
    answer = "Hello from the stand-in for this run."
    mock_server, mock_url = mock_model_mod.start([{"text": answer}] * 4)
    try:
        books_url = __import__("tests.books_standin", fromlist=["url"]).url()
        cfg = S.render(books_url=books_url, model="mock/mock-small", mock_url=mock_url)
        env, work = _run_env(tmp_path / "trial", "made-up")
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        proc = _run(chat_path, env, work, "Say hello.")
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert answer in proc.stdout, out[-4000:]
        assert "UnexpectedStatus: 403" not in out, out[-4000:]
        assert proc.returncode == 0, out[-4000:]
    finally:
        mock_server.shutdown()
        mock_server.server_close()


# ---------------------------------------------------------------------------
# Made-up books and the books server (open page), shared by the card checks
# ---------------------------------------------------------------------------

LINK_LINE = "The card waits for you. Answer it on its page:"


def _invoice_call() -> dict:
    import test_books_results as results_mod

    return {"call": {"name": "books_create_invoice", "arguments": dict(results_mod.INVOICE_FIELDS)}}


def _start_books(tmp_path: Path, tag: str, monkeypatch):
    """Made-up books and the books server with the open page; the caller stops both."""
    import test_books_results as results_mod
    from tests.support import chatcheck

    books = results_mod._Books(tag)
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
    env["ERPCLAW_TODAY"] = results_mod.LIVE_TODAY
    env["ERPCLAW_MAIL_DIR"] = str(mail_dir)
    env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
    env["TZ"] = "UTC"
    env.pop("ERPCLAW_BOOKS_TOOLS", None)
    env.pop("ERPCLAW_BOOKS_TOKEN", None)
    env.pop("ERPCLAW_ALLOW_OWNER_RUNTIME", None)
    try:
        server_proc, _drain, public_url = chatcheck.start_books_server(env)
    except Exception:
        books.close()
        raise
    return books, public_url, server_proc


def _invoice_count(books) -> int:
    import test_books_inbox as inbox_mod

    return inbox_mod._invoice_count(books)


# ---------------------------------------------------------------------------
# 2. A books card through `run`
# ---------------------------------------------------------------------------

def test_run_waits_for_a_books_card_and_prints_where_to_answer(tmp_path, monkeypatch):
    """One change through `run`: the card waits, nothing posts, `run` prints the
    link of its page and ends 0; the card lives the waiting life of 24 hours, not
    10 minutes; a Yes on that page posts."""
    import test_books_inbox as inbox_mod
    import test_books_results as results_mod
    from tests.support import pageclient

    chat_path = _resolve_chat_binary()
    books, public_url, server_proc = _start_books(tmp_path, "runcard", monkeypatch)
    mock_server, mock_url = mock_model_mod.start(
        [_invoice_call(), {"text": "The invoice card is ready."}] + [{"text": "Done."}] * 4)
    try:
        cfg = S.render(books_url=public_url, model="mock/mock-small", mock_url=mock_url)
        env, work = _run_env(tmp_path / "trial", books.token)
        env["ERPCLAW_TODAY"] = results_mod.LIVE_TODAY
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        proc = _run(chat_path, env, work, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert "Cancelled a request for input this run cannot answer" not in out, out[-4000:]
        lines = [line for line in proc.stdout.splitlines() if line.startswith(LINK_LINE)]
        assert len(lines) == 1, out[-4000:]
        link = lines[0][len(LINK_LINE):].strip()
        assert link.startswith(public_url + "/a/"), lines
        assert proc.returncode == 0, out[-4000:]

        # The card waits on its page after the run ended; nothing posted by itself.
        assert _invoice_count(books) == 0
        page = pageclient.Page(public_url)
        token = pageclient.token_from_link(link)
        shown = page.get(token)
        assert shown.get("state") == "waits", shown
        assert shown.get("action") == "create_invoice", shown
        assert shown.get("footer", "").endswith("Valid 24 hours. Rechecked before saving."), shown
        assert 23 * 3600 < shown.get("expires_in_sec", 0) <= 24 * 3600, shown

        # The person answers Yes on the page: it posts.
        answered = page.yes(token)
        assert answered.get("state") == "posted", answered
        assert _invoice_count(books) == 1
    finally:
        mock_server.shutdown()
        mock_server.server_close()
        inbox_mod._stop_books(books, server_proc)


# ---------------------------------------------------------------------------
# 4. A books card through `serve` and the web page, as before (guard)
# ---------------------------------------------------------------------------

def test_serve_card_path_is_unchanged(tmp_path, monkeypatch):
    """One card through `serve`: the books card form shows its page link, the card
    keeps its 10 minutes, a Yes on the page posts, and the turn ends with the
    posted result."""
    import test_books_inbox as inbox_mod
    import test_books_results as results_mod
    from tests.support import chatcheck, pageclient

    books, chat, sid, mock_server, public_url, server_proc = results_mod._start_world(
        tmp_path, "servecard", [_invoice_call(), {"text": "Posted."}] + [{"text": "Done."}] * 4,
        monkeypatch)
    try:
        chat.prompt(sid, "Create an invoice for Acme Corporation: 2 x Copper Wire.")
        form = chatcheck.wait_for_form(chat, set(), 120)
        assert form, "no books card form appeared"
        assert form["url"].startswith(public_url + "/a/"), form
        assert _invoice_count(books) == 0
        shown = pageclient.Page(public_url).get(pageclient.token_from_link(form["url"]))
        assert 0 < shown.get("expires_in_sec", 0) <= 600, shown
        answered = pageclient.Page(public_url).yes(pageclient.token_from_link(form["url"]))
        assert answered.get("state") == "posted", answered
        assert chat.wait_idle(sid, 120), "the card turn did not end"
        parts = results_mod._tool_parts(chat.raw_messages(sid))
        posted = [json.loads(part["text"]) for part in parts if part["name"] == "books_create_invoice"]
        assert len(posted) == 1 and posted[0]["kind"] == "posted", parts
        assert _invoice_count(books) == 1
    finally:
        inbox_mod._stop_chat(chat, mock_server)
        inbox_mod._stop_books(books, server_proc)


# ---------------------------------------------------------------------------
# 3. The full-screen chat with the books
# ---------------------------------------------------------------------------

class _Screen:
    """The full-screen chat in a pseudo-terminal: its output is drained and kept."""

    def __init__(self, argv: list[str], env: dict, cwd: Path):
        import fcntl
        import pty
        import struct
        import termios
        import threading

        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
        env = dict(env)
        env["TERM"] = "xterm-256color"
        self.proc = subprocess.Popen(argv, env=env, cwd=str(cwd), stdin=slave, stdout=slave,
                                     stderr=slave, start_new_session=True, close_fds=True)
        os.close(slave)
        self.chunks: list[bytes] = []
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()

    def _drain(self) -> None:
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                return
            if not data:
                return
            self.chunks.append(data)

    def text(self) -> str:
        return b"".join(self.chunks).decode("utf-8", "replace")

    def plain(self) -> str:
        """The screen's words without the terminal's control sequences, spaces joined."""
        import re

        words = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[@-Z\\-_]", " ", self.text())
        return " ".join(words.split())

    def send(self, data: str) -> None:
        os.write(self.master, data.encode("utf-8"))

    def stop(self) -> None:
        import signal

        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=15)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.proc.wait(timeout=15)
        try:
            os.close(self.master)
        except OSError:
            pass


def _wait_for(check, timeout: float, step: float = 0.5):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(step)
    return None


def _model_saw(mock_server, needle: str) -> bool:
    return needle in json.dumps(getattr(mock_server, "requests", []), default=str)


def test_fullscreen_chat_answers_a_books_card(tmp_path, monkeypatch):
    """The full-screen chat: a plain question gets its answer on the screen, then
    one change makes a books card that waits on its page; a Yes there posts and the
    chat's turn goes on with the posted result."""
    import test_books_inbox as inbox_mod
    import test_books_results as results_mod
    from tests.support import pageclient

    chat_path = _resolve_chat_binary()
    books, public_url, server_proc = _start_books(tmp_path, "fullcard", monkeypatch)
    plain = "Plain answer from the stand-in."
    mock_server, mock_url = mock_model_mod.start(
        [{"text": plain}, _invoice_call(), {"text": "The invoice is saved."}] + [{"text": "Done."}] * 4)
    screen = None
    try:
        cfg = S.render(books_url=public_url, model="mock/mock-small", mock_url=mock_url)
        env, work = _run_env(tmp_path / "trial", books.token)
        env.pop("OPENCODE_PRINT_LOGS", None)
        env["ERPCLAW_TODAY"] = results_mod.LIVE_TODAY
        (work / "opencode.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        screen = _Screen([chat_path, "--standalone", "--prompt", "Say hello."], env, work)
        # The composer holds the prompt once the screen is up; Enter sends it.
        assert _wait_for(lambda: "Say hello." in screen.plain(), 90), screen.plain()[-3000:]
        screen.send("\r")
        sent = _wait_for(lambda: _model_saw(mock_server, "Say hello."), 120)
        assert sent, (len(mock_server.requests), screen.plain()[-1500:])
        assert _wait_for(lambda: plain in screen.plain(), 60), screen.plain()[-3000:]

        screen.send("Create an invoice for Acme Corporation: 2 x Copper Wire.")
        _wait_for(lambda: "Copper Wire." in screen.plain(), 15)
        screen.send("\r")
        page = pageclient.Page(public_url)

        def waiting_card():
            payload = page.waiting() or {}
            mine = payload.get("mine") or []
            return mine[0]["link"] if mine and mine[0].get("link") else None

        link = _wait_for(waiting_card, 120)
        assert link, screen.plain()[-3000:]
        assert _invoice_count(books) == 0
        answered = page.yes(pageclient.token_from_link(link))
        assert answered.get("state") == "posted", answered
        assert _invoice_count(books) == 1
        assert _wait_for(lambda: _model_saw(mock_server, '\\"kind\\": \\"posted\\"')
                         or _model_saw(mock_server, '"kind": "posted"'), 120), mock_server.requests[-1:]
        assert screen.proc.poll() is None, screen.plain()[-3000:]
    finally:
        if screen is not None:
            screen.stop()
        mock_server.shutdown()
        mock_server.server_close()
        inbox_mod._stop_books(books, server_proc)
