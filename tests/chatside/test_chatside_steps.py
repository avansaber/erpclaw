"""A limit on the model steps of one turn, for every model.

The chat program stops the tool loop of one turn at opencode's own agent
setting ``steps`` and makes the model answer in text (rule 7: a turn ends).
At the pin (``packages/core/src/session/runner/llm.ts:261-279``,
``step.ts:119-120`` and ``step.ts:328``) the request numbered ``steps`` of a
turn carries opencode's ``MAX_STEPS_PROMPT`` and tool choice "none", and is
the last request of the turn; the count starts again at each new message
of the person.

The limit is 20: the largest number of tool calls in one passed turn,
measured, is 7; twice 7 is 14, under the floor of 20.

The runs of the chat program need ERPCLAW_CHAT_PATH (the built chat
program under test), as the other runtime tests here. The model is the
stand-in (``chatside/mock_model.py``, provider ``mock``); the books server
is a stand-in tool server with one read tool.
"""

import asyncio
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model  # noqa: E402
from chatside import settings as S  # noqa: E402
import consent_stand_in  # noqa: E402

CUSTOMER = REPO / "chatside" / "customer-opencode.json"
BOOKS = "http://127.0.0.1:8001"
MOCK = "http://127.0.0.1:9"
ROUTES = (
    {"model": "anthropic/claude-sonnet-5-5#high"},
    {"model": S.haiku_model()},
    {"model": "openrouter/qwen/qwen3.5-9b"},
    {"model": "openrouter/qwen/qwen3.5-27b"},
    {"model": "mock/mock-small", "mock_url": MOCK},
    {"model": "mock/mock-large", "mock_url": MOCK},
)
# The runner's limit for one turn (seconds).
RUNNER_LIMIT = 120
READ = {"name": "books_get_metric", "arguments": {"metric": "receivables"}}
ANSWER = "You are owed 585.00 USD."
STOPPED = "I stopped: the step limit of this turn was reached."


# -- the settings -------------------------------------------------------


def test_the_limit_is_twenty():
    assert S.AGENT_STEPS == 20


def test_render_sets_steps_on_the_agent_of_every_route():
    for kwargs in ROUTES:
        cfg = S.render(books_url=BOOKS, **kwargs)
        assert cfg["agents"]["erpclaw"]["steps"] == 20, kwargs
        assert "steps" not in cfg["agents"]["title"], kwargs
        assert "steps" not in cfg, kwargs


def test_customer_file_sets_steps_on_the_agent():
    cfg = json.loads(CUSTOMER.read_text(encoding="utf-8"))
    assert cfg["agents"]["erpclaw"]["steps"] == 20
    assert "title" not in cfg["agents"]  # titles on in the customer settings
    assert "steps" not in cfg
    rendered = S.render(books_url="https://books.example.com", model=cfg["model"])
    assert cfg["agents"]["erpclaw"]["steps"] == rendered["agents"]["erpclaw"]["steps"]


# -- the looping stand-in model -----------------------------------------


def _post(base_url, body):
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = resp.read().decode("utf-8")
    events = [e for e in payload.split("\n\n") if e.strip()]
    first = json.loads(events[0].split("data:", 1)[1])
    second = json.loads(events[1].split("data:", 1)[1])
    return first["choices"][0]["delta"], second["choices"][0]["finish_reason"]


def test_mock_loop_calls_until_the_tools_are_off():
    server, base = mock_model.start([{"loop": READ, "text": STOPPED}, {"text": "next"}])
    try:
        body = {"model": "mock-small", "messages": [], "stream": True, "tool_choice": "auto"}
        ids = []
        for _ in range(30):
            delta, finish = _post(base, body)
            assert finish == "tool_calls"
            call = delta["tool_calls"][0]
            assert call["function"]["name"] == READ["name"]
            assert json.loads(call["function"]["arguments"]) == READ["arguments"]
            ids.append(call["id"])
        assert len(set(ids)) == 30
        delta, finish = _post(base, dict(body, tool_choice="none"))
        assert (delta.get("content"), finish) == (STOPPED, "stop")
        delta, finish = _post(base, body)
        assert (delta.get("content"), finish) == ("next", "stop")
    finally:
        server.shutdown()
        server.server_close()


def test_mock_loop_without_tool_choice_keeps_calling():
    server, base = mock_model.start([{"loop": READ, "text": STOPPED}])
    try:
        for _ in range(3):
            _, finish = _post(base, {"model": "mock-small", "messages": [], "stream": True})
            assert finish == "tool_calls"
    finally:
        server.shutdown()
        server.server_close()


# -- the chat program ---------------------------------------------------


class _StandInBooks:
    """A tool server on 127.0.0.1 with one read tool, ``get_metric``."""

    def __init__(self) -> None:
        import uvicorn
        from mcp.server.lowlevel import Server
        from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

        self.calls: list = []
        lock = threading.Lock()

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=[Tool(
                name="get_metric",
                description="Read one figure of the books.",
                input_schema={"type": "object",
                              "properties": {"metric": {"type": "string"}},
                              "required": ["metric"]})])

        async def on_call_tool(ctx, params):
            if consent_stand_in.is_check(params):
                return consent_stand_in.live_result()
            with lock:
                self.calls.append((params.name, dict(params.arguments or {})))
            text = json.dumps({"kind": "answer", "sentence": ANSWER})
            return CallToolResult(content=[TextContent(type="text", text=text)], is_error=False)

        app = Server("books", on_list_tools=on_list_tools,
                     on_call_tool=on_call_tool).streamable_http_app(host="127.0.0.1")
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self.url = f"http://127.0.0.1:{self._sock.getsockname()[1]}"
        self._server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.run(self._server.serve(sockets=[self._sock]))

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + 15
        while not self._server.started:
            if time.monotonic() > deadline or not self._thread.is_alive():
                raise RuntimeError("the stand-in tool server did not start")
            time.sleep(0.05)

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)
        self._sock.close()


def _resolve_chat_binary():
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


@pytest.fixture
def chat_run(tmp_path):
    """Start the stand-in tool server, the stand-in model and the chat program."""
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    started: dict = {}

    def run(script):
        books = _StandInBooks()
        books.start()
        started["books"] = books
        model, mock_url = mock_model.start(script)
        started["model"] = model
        cfg = S.render(books_url=books.url, model="mock/mock-small", mock_url=mock_url)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books.url,
            books_token="dummy-token",
            books_today="2026-11-19",
            trial_dir=str(tmp_path / "trial"),
            settings=cfg,
            keep_keys=(),
        )
        started["chat"] = chat
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        return books, model, chat, sid

    yield run
    chat = started.get("chat")
    if chat is not None:
        try:
            chat.stop()
        except Exception:
            pass
    model = started.get("model")
    if model is not None:
        model.shutdown()
        model.server_close()
    books = started.get("books")
    if books is not None:
        books.stop()


def _turn(chat, sid, text):
    began = time.monotonic()
    chat.prompt(sid, text)
    chat.wait_idle(sid, RUNNER_LIMIT - 10)
    return time.monotonic() - began


def _texts(parts):
    return [p["text"] for p in parts if p["type"] == "text" and p["text"].strip()]


def _settled(model, count, seconds=2.0):
    """The stand-in model got no request after the turn ended."""
    time.sleep(seconds)
    return len(model.requests) == count


def test_a_looping_read_ends_at_the_limit_with_a_text(chat_run):
    books, model, chat, sid = chat_run([
        {"loop": READ, "text": STOPPED},
        {"loop": READ, "text": STOPPED + " Again."},
    ])
    # The turn ends at the limit: exactly AGENT_STEPS requests, the tools
    # off on the last one only, and no request after (no clock;
    # the count is the proof, and wait_idle itself errors past its limit).
    _turn(chat, sid, "How much am I owed?")
    requests = list(model.requests)
    assert len(requests) == S.AGENT_STEPS, len(requests)
    # Every request but the one at the limit offers the tools; that one,
    # opencode's own, turns them off, and it is the last of the turn.
    assert [r.get("tool_choice") == "none" for r in requests] == \
        [False] * (S.AGENT_STEPS - 1) + [True]
    assert requests[-1].get("tools"), "the request at the limit keeps the tool list"
    assert books.calls == [("get_metric", READ["arguments"])] * (S.AGENT_STEPS - 1)
    assert _settled(model, S.AGENT_STEPS)
    parts = chat.messages(sid)
    assert _texts(parts)[-1] == STOPPED
    assert parts[-1]["type"] == "text"
    tools = [p for p in parts if p["type"] == "tool"]
    assert len(tools) == S.AGENT_STEPS - 1
    assert all(p["state"].get("status") == "completed" for p in tools)

    # The count starts again at the next message of the person.
    _turn(chat, sid, "And now?")
    second = list(model.requests)[S.AGENT_STEPS:]
    assert len(second) == S.AGENT_STEPS, len(second)
    assert [r.get("tool_choice") == "none" for r in second] == \
        [False] * (S.AGENT_STEPS - 1) + [True]
    assert len(books.calls) == 2 * (S.AGENT_STEPS - 1)
    assert _settled(model, 2 * S.AGENT_STEPS)
    assert _texts(chat.messages(sid))[-1] == STOPPED + " Again."


def test_seven_reads_then_a_text_are_not_cut(chat_run):
    books, model, chat, sid = chat_run([{"call": READ}] * 7 + [{"text": ANSWER}])
    seconds = _turn(chat, sid, "How much am I owed?")
    assert seconds < RUNNER_LIMIT / 2, f"the turn took {seconds:.1f} s"
    requests = list(model.requests)
    assert len(requests) == 8, len(requests)
    assert all(r.get("tool_choice") != "none" for r in requests)
    assert len(books.calls) == 7
    assert _settled(model, 8)
    parts = chat.messages(sid)
    assert _texts(parts) == [ANSWER]
    assert parts[-1]["type"] == "text"
    tools = [p for p in parts if p["type"] == "tool"]
    assert len(tools) == 7
    assert all(p["state"].get("status") == "completed" for p in tools)
