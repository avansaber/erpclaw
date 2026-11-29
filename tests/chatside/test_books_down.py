"""When the books cannot be reached at all, the turn ends with the plain line.

Patch 22 has a session's first turn wait for the books tools. Its
outcome "late" ends the turn with "The books are not reachable yet; try
again in a moment." and no model call. Its outcome "failed" (nothing
listens at the books address, or the connection is refused, also when
asked once more) left the turn as before: the model answered without the
books tools and could say that no tool fits. Now "failed" ends the turn
exactly like "late": the same plain line, and the model is not called.

Static checks run on a copy of the pinned source with every patch applied
in name order. Live checks need ``ERPCLAW_CHAT_PATH`` (the built program),
a recording stand-in model and a books address where nothing listens.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from test_books_ready import (  # noqa: E402
    BOOKS_TOOL,
    ERROR_SCRIPT,
    LINE,
    LINE_TYPE,
    MOCK,
    MODEL_SCRIPT,
    PATCH,
    PATCH_21,
    PATCHES,
    PIN,
    REFUSED,
    RUNNER,
    WAIT_S,
    _added_text,
    _assert_no_refused_call,
    _Books,
    _browser_dir,
    _chat,
    _chromium_exe,
    _code,
    _connect_failed_lines,
    _failed_idles,
    _free_port,
    _norm,
    _of_type,
    _requests,
    _resolve_chat_binary,
    _resolve_source_dir,
    _run,
    _run_script,
    _session_url,
    _stop,
    _tool_names,
    mock_model_mod,
)

ASKED = "How much do our customers owe us in total?"


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_22_is_present_after_patch_21():
    # After patch 21, not necessarily last: a later patch may follow it.
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH_21 in names, names
    assert names.index(PATCH.name) > names.index(PATCH_21), names


def test_the_runner_ends_a_failed_turn_with_the_plain_line():
    runner = _code(_added_text(PATCH, RUNNER))
    assert 'if (books === "failed") return yield* booksNotReady()' in runner, runner
    assert 'if (books === "late") return yield* booksNotReady()' in runner, runner
    # One end for both outcomes: the line and its type are read from the module once.
    assert runner.count("ErpclawBooksReady.BOOKS_NOT_READY_TEXT") == 1, runner
    assert runner.count("ErpclawBooksReady.BOOKS_NOT_READY_TYPE") == 1, runner
    assert LINE not in runner


@pytest.fixture(scope="module")
def patched_runner(tmp_path_factory) -> str:
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-down") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, [p.name for p in patches]
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return (dst / RUNNER).read_text(encoding="utf-8")


def test_a_failed_turn_ends_after_the_message_is_in_and_before_any_model(patched_runner):
    text = patched_runner
    ready = text.index("const ready = yield* restore(")
    promote = text.index("SessionInbox.promote(", ready)
    late = text.index('if (books === "late")', ready)
    failed = text.index('if (books === "failed")', ready)
    load = text.index("context.load(selected)", ready)
    # The person's message is delivered first; neither outcome ever loads a model.
    assert promote < late < load
    assert promote < failed < load
    helper = text[text.index("const booksNotReady = "):text.index("const prepareContext = ")]
    assert "new StepFailedError(" in helper
    assert "type: ErpclawBooksReady.BOOKS_NOT_READY_TYPE" in helper
    assert "message: ErpclawBooksReady.BOOKS_NOT_READY_TEXT" in helper


# ---------------------------------------------------------------------------
# Live: the built chat program, books where nothing listens
# ---------------------------------------------------------------------------

def test_live_books_down_show_the_plain_line_and_no_model_call(tmp_path):
    """Nothing listens at the books address: the first turn asks once more,
    fails at once, and ends with the one plain line; the recording stand-in
    model sees no request, and the page shows the line. Once the books
    listen, trying again is still the session's first turn and gets the
    tools."""
    _resolve_chat_binary()
    _chromium_exe()
    browser_dir = _browser_dir(tmp_path)
    books = _Books(port=_free_port())  # not started: nothing listens at its address
    mock, mock_url = mock_model_mod.start(MODEL_SCRIPT)
    chat = None
    try:
        chat = _chat(tmp_path, "down", books.url, mock_url)
        trial = tmp_path / "down"
        sid = chat.session("owner", MOCK)
        asked = time.monotonic()
        chat.prompt(sid, ASKED)
        assert chat.wait_idle(sid, 120), "the first turn did not end"
        # Refused at once: no wait for the bound.
        assert time.monotonic() - asked < WAIT_S - 5, "the turn waited for books that nothing answers"
        assert _requests(mock) == [], "the turn reached the model without the books tools"
        assert books.lists == [] and books.calls == []
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert _of_type(raw, "assistant") == [], _of_type(raw, "assistant")
        users = _of_type(raw, "user")
        assert len(users) == 1 and ASKED in json.dumps(users[0]), users
        failed = _failed_idles(raw)
        assert len(failed) == 1, raw
        assert failed[0].get("error", {}).get("type") == LINE_TYPE, failed[0]
        assert failed[0].get("error", {}).get("message") == LINE, failed[0]
        # The start's attempt and the first turn's one more attempt both failed.
        time.sleep(1)
        assert len(_connect_failed_lines(trial)) >= 2, _connect_failed_lines(trial)

        seen = _run_script(browser_dir, ERROR_SCRIPT,
                           {"READY_URL": _session_url(chat, sid), "READY_ASKED": ASKED})
        assert seen["pageerrors"] == [], seen["pageerrors"]
        assert seen["cards"] == 1, seen
        assert _norm(seen["errorText"]) == LINE, seen["errorText"]
        assert _norm(seen["bodyText"]).count(LINE) == 1, seen["bodyText"][-2000:]
        assert REFUSED not in seen["bodyText"]

        # The books listen now: trying again asks once more, gets the tools,
        # and the call is answered.
        books.start()
        chat.prompt(sid, "Try again: " + ASKED)
        assert chat.wait_idle(sid, 120), "the second try did not end"
        bodies = _requests(mock)
        assert bodies and BOOKS_TOOL in _tool_names(bodies[0]), [sorted(_tool_names(b)) for b in bodies]
        assert len(books.calls) == 1, books.calls
        raw = chat.raw_messages(sid)
        _assert_no_refused_call(raw)
        assert len(_failed_idles(raw)) == 1
    finally:
        _stop(chat, mock, books)


def test_live_a_refused_books_address_twice_never_reaches_the_model(tmp_path):
    """The books stay down: each try of the session's first turn ends with
    the plain line and no model call (no answer yet, so each try is still a
    first turn)."""
    _resolve_chat_binary()
    mock, mock_url = mock_model_mod.start([{"text": "first"}, {"text": "second"}])
    chat = None
    try:
        chat = _chat(tmp_path, "twice", f"http://127.0.0.1:{_free_port()}", mock_url)
        sid = chat.session("owner", MOCK)
        for one in (ASKED, "And now?"):
            chat.prompt(sid, one)
            assert chat.wait_idle(sid, 120), f"the turn {one!r} did not end"
        assert _requests(mock) == [], "a turn reached the model without the books tools"
        raw = chat.raw_messages(sid)
        assert _of_type(raw, "assistant") == []
        failed = _failed_idles(raw)
        assert len(failed) == 2, raw
        assert all(f.get("error", {}).get("message") == LINE for f in failed), failed
    finally:
        _stop(chat, mock)
