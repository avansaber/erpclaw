"""Books that do not accept the token of this chat say so in the conversation.

With an old or an empty books token the books answer 401, and the chat ended the turn with "The books are not
reachable yet; try again in a moment.", which sends a person to wait for books that are there. Patch 52 ends such a
turn with one other plain line: the books do not accept the token of this chat, and the chat is to be started again
with the token that the books server shows. It reads the 401 from the status that the chat's MCP client writes into
its error (``HTTP 401``), at the first turn's wait for the books and at the consent check of each step. Books that do
not answer at all keep their line. No token, and no part of one, is in the line, in the chat's output or store, in the
books' output, or in this test's output: the token is never put in an assert message.

The bun case runs the patch's own test in the patched source (``OPENCODE_SRC_DIR`` or ``~/v3/opencode-src``). The live
cases need ``ERPCLAW_CHAT_PATH`` (the built program); they run the books server on made-up books in one SQLite file,
with the scripted model.
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, bun_environment, make_tree, passed_test_names, remove_tree  # noqa: E402
from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import _resolve_bun, _resolve_chat_binary  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "52-erpclaw-books-token.patch"
README = PATCHES / "README.md"
READY = "packages/core/src/session/runner/erpclaw-books-ready.ts"
CHECK = "packages/core/src/session/runner/erpclaw-consent-check.ts"
RUNNER = "packages/core/src/session/runner/llm.ts"
BUN_TEST = "packages/core/test/erpclaw-books-token.test.ts"
CASES = [
    "the line is fixed, names no token, and is not a model provider's error",
    "the first turn's wait: a 401 is refused, books that do not answer stay failed",
    "the consent check: a call the books answered 401 ends with the line, any other failure as before",
]

LINE = "The books do not accept the token of this chat. Make a new token with the command of step 4 of the README, and start the chat again with it."
LINE_TYPE = "erpclaw.books-token-refused"
NOT_READY = "The books are not reachable yet; try again in a moment."
TODAY = "2026-11-15"


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" b/", 1)[1] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def test_the_patch_reads_the_401_only_and_the_readme_names_it():
    assert _patch_files(PATCH) == [READY, CHECK, RUNNER, BUN_TEST]
    text = PATCH.read_text(encoding="utf-8")
    added = "\n".join(line[1:] for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    # The line is written once in the code (the bun test writes it out again); the old line stays as it was.
    code = "\n".join(line[1:] for line in text.split(f"diff --git a/{BUN_TEST}")[0].splitlines()
                     if line.startswith("+") and not line.startswith("+++"))
    assert code.count(f'"{LINE}"') == 1 and code.count(f'"{LINE_TYPE}"') == 1
    removed = [line for line in text.splitlines() if line.startswith("-") and not line.startswith("---")]
    assert not [line for line in removed if NOT_READY in line]
    # Nothing in the patch reads a token or a header: only the status in the error.
    for word in ("ERPCLAW_BOOKS_TOKEN", "Authorization", "Bearer", "process.env"):
        assert word not in added, word
    assert "HTTP 401" in added
    line = next(one for one in README.read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in ("401", "do not accept the token", "keep their line", "No token"):
        assert words in line, words


def test_bun_a_401_ends_the_turn_with_the_line(tmp_path, request):
    bun = _resolve_bun()
    tree = make_tree(tmp_path / "src", PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    request.addfinalizer(lambda: remove_tree(tree))
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    report = tmp_path / "token.xml"
    done = subprocess.run([bun, "test", str(Path(BUN_TEST).relative_to("packages/core")), "test/erpclaw-books-ready.test.ts",
                           "test/erpclaw-consent-check.test.ts", "--reporter=junit", f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / "core", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    assert set(CASES) <= set(passed_test_names(report)), out[-3000:]


def _parts(token: str, size: int = 8) -> set[str]:
    return {token[at:at + size] for at in range(0, max(len(token) - size + 1, 0))}


def _holds_token(data: bytes, token: str) -> bool:
    if not token:
        return False
    return any(part.encode() in data for part in _parts(token) | {token})


def _files_holding(folder: Path, token: str) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*")
                  if path.is_file() and _holds_token(path.read_bytes(), token))


class _Books:
    """The books server on made-up books in one SQLite file, marked so that the chat needs no consent card."""

    def __init__(self, folder: Path):
        from test_theme_contrast import _FileBooks

        self.folder = folder
        self.file = _FileBooks(folder)
        self.server = None
        self.drain = None
        self.url = ""

    def start(self) -> str:
        from erpclaw_core.db import EVAL_MARK, mark_demo
        from tests.support import chatcheck

        url = self.file.setup()
        mark_demo(self.file.engine, EVAL_MARK)
        state = self.folder / "books-state"
        state.mkdir()
        env = dict(os.environ)
        env.update(ERPCLAW_DATABASE_URL=url, ERPCLAW_BOOKS_STATE_DIR=str(state), ERPCLAW_MAIL_DIR=str(self.folder),
                   TZ="UTC")
        for name in ("ERPCLAW_TODAY", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_TOKEN",
                     "ERPCLAW_MIGRATION_URL"):
            env.pop(name, None)
        self.server, self.drain, self.url = chatcheck.start_books_server(env)
        return self.file.token

    def new_token(self) -> str:
        from erpclaw_core import administration

        with self.file.engine.begin() as conn:
            return administration.issue_token(conn, "owner")

    def output(self) -> str:
        return self.drain.text() if self.drain is not None else ""

    def stop(self) -> None:
        from tests.support import chatcheck

        if self.server is not None:
            chatcheck.stop_process(self.server)
        self.file.close()


def _last_error(messages: list[dict]) -> dict | None:
    ends = [one for one in messages if one.get("type") == "idle"]
    return ends[-1].get("error") if ends else None


def _run(tmp_path: Path, token_of, steps) -> tuple[list[dict], dict]:
    """Starts the books and the chat, plays the steps, and gives the conversation and what to look for a token in."""
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    books = _Books(tmp_path)
    mock, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 4)
    chat = None
    try:
        good = books.start()
        token = token_of(good)
        trial = tmp_path / "trial"
        chat = chatdrive.Chat(
            chat_path=chat_path, books_url=books.url, books_token=token, books_today=TODAY, trial_dir=str(trial),
            settings=S.render(books_url=books.url, model="mock/mock-small", mock_url=mock_url), keep_keys=())
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        steps(chat, sid, books)
        messages = chat.raw_messages(sid)
        chat_output = chat._drain.text() if chat._drain is not None else ""
    finally:
        if chat is not None:
            chat.stop()
        mock.shutdown()
        mock.server_close()
        books.stop()
    seen = {"token": token, "good": good, "chat_output": chat_output, "books_output": books.output(),
            "trial": trial, "requests": len(mock.requests), "messages": messages}
    return messages, seen


def _no_token_anywhere(token: str, seen: dict) -> None:
    # Each finding is a plain yes or no before its assert, so a failure shows where a token was found and never the
    # token or the text around it.
    in_conversation = _holds_token(repr(seen["messages"]).encode(), token)
    assert not in_conversation, "a token in the conversation"
    in_chat_output = _holds_token(seen["chat_output"].encode(), token)
    assert not in_chat_output, "a token in the chat's output"
    in_books_output = _holds_token(seen["books_output"].encode(), token)
    assert not in_books_output, "a token in the books' output"
    # The chat's own store and logs, and its work folder, whose settings name only the variable.
    in_files = bool(_files_holding(seen["trial"], token))
    assert not in_files, "a token in the chat's files"


@pytest.mark.parametrize("token_of", [lambda good: secrets.token_urlsafe(32), lambda good: ""], ids=["old", "empty"])
def test_live_a_token_the_books_do_not_accept_ends_the_first_turn_with_the_line(tmp_path, token_of):
    def steps(chat, sid, books):
        chat.prompt(sid, "Who owes me money?")
        chat.wait_idle(sid, 120)

    messages, seen = _run(tmp_path, token_of, steps)
    _no_token_anywhere(seen["token"], seen)
    _no_token_anywhere(seen["good"], seen)
    assert _last_error(messages) == {"type": LINE_TYPE, "message": LINE}
    assert seen["requests"] == 0
    assert '"POST /mcp HTTP/1.1" 401' in seen["books_output"]


def test_live_new_books_tokens_in_a_conversation_end_the_next_turn_with_the_line(tmp_path):
    news: list[str] = []

    def steps(chat, sid, books):
        chat.prompt(sid, "Hello?")
        chat.wait_idle(sid, 120)
        assert _last_error(chat.raw_messages(sid)) is None
        news.append(books.new_token())
        chat.prompt(sid, "And now?")
        chat.wait_idle(sid, 120)

    messages, seen = _run(tmp_path, lambda good: good, steps)
    _no_token_anywhere(seen["token"], seen)
    _no_token_anywhere(news[0], seen)
    assert _last_error(messages) == {"type": LINE_TYPE, "message": LINE}
    # The first turn had its answer; the second never reached the model.
    assert seen["requests"] == 1


def test_live_books_that_do_not_answer_keep_their_line(tmp_path, request):
    from tests.support import chatdrive
    from tests.support.ports import closed_port

    chat_path = _resolve_chat_binary()
    token = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{closed_port(request)}/mcp"
    mock, mock_url = mock_model_mod.start([{"text": "Hello from the stand-in."}] * 4)
    trial = tmp_path / "trial"
    chat = chatdrive.Chat(chat_path=chat_path, books_url=url, books_token=token, books_today=TODAY,
                          trial_dir=str(trial),
                          settings=S.render(books_url=url, model="mock/mock-small", mock_url=mock_url), keep_keys=())
    try:
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        chat.prompt(sid, "Who owes me money?")
        chat.wait_idle(sid, 120)
        messages = chat.raw_messages(sid)
        output = chat._drain.text() if chat._drain is not None else ""
    finally:
        chat.stop()
        mock.shutdown()
        mock.server_close()
    _no_token_anywhere(token, {"messages": messages, "chat_output": output, "books_output": "", "trial": trial})
    assert _last_error(messages) == {"type": "erpclaw.books-not-ready", "message": NOT_READY}
    assert mock.requests == []
