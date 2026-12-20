"""The chat program always sends the model its runner uses.

The session's own model first; the non-interactive ``run`` without ``--model`` stores none, so the patch then sends
the agent's model, as the runner picks it (``SessionRunnerModel.select``). With no agent model the turn sends nothing
(patch 24): no fallback.
A model change in a session sends the new route with the next tool call. The
runtime tests need ERPCLAW_CHAT_PATH (the built chat program).
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
import consent_stand_in  # noqa: E402
from test_chatside_route_header import (MCP_FILES, PATCH, PIN, _free_port,  # noqa: E402
                                        _resolve_chat_binary, _resolve_source_dir)


@pytest.fixture(scope="module")
def patched_files(tmp_path_factory):
    """The three files of the patch at the pin, with the patch applied."""
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("sent-route-files")
    raw = subprocess.run(["git", "-C", str(src), "archive", PIN, *MCP_FILES],
                         capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        archive.extractall(dst, filter="data")
    subprocess.run(["git", "apply", "--unsafe-paths", "--directory", str(dst), str(PATCH)],
                   cwd=dst, capture_output=True, check=True)
    return dst


def test_the_patch_sends_the_runners_model_when_the_session_stores_none(patched_files):
    tool = (patched_files / "packages/core/src/tool/mcp.ts").read_text(encoding="utf-8")
    body = tool[tool.index("const runnerModel"):tool.index("const lock")]
    session_first = body.index("if (info.model)")
    agent_next = body.index("agents.select(info.agent)")
    available = body.index("models.available()")
    fallback_last = body.index("resolver.fallback()")
    assert session_first < agent_next < available < fallback_last
    call = tool[tool.index("const route = yield* runnerModel(context.sessionID)"):]
    assert "${model.providerID}/${model.id}" in call[:600]
    for node in ("Agent.node", "Model.node", "ModelResolver.node", "SessionStore.node"):
        assert node in tool[tool.index("export const node"):]


def _books_stand_in(recorded: list):
    """A dummy MCP server that records the metadata of each tools/call."""
    from mcp.server.lowlevel import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    async def _list_tools(ctx, params):
        return ListToolsResult(tools=[Tool(
            name="get_metric", title="Get metric", description="Get a business figure.",
            input_schema={"type": "object", "properties": {"metric": {"type": "string"}},
                          "required": ["metric"]})])

    async def _call_tool(ctx, params):
        if consent_stand_in.is_check(params):
            return consent_stand_in.live_result()
        recorded.append(dict(ctx.meta) if ctx.meta else {})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(
            {"kind": "read", "action": "get_metric", "text": "1.00", "data": {"value": "1.00"},
             "amounts": [], "source": None}))], is_error=False)

    import uvicorn

    app = Server("dummy", on_list_tools=_list_tools, on_call_tool=_call_tool).streamable_http_app()
    service = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=_free_port(), log_level="error"))
    thread = threading.Thread(target=service.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not service.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert service.started, "the dummy MCP server did not start"
    port = service.servers[0].sockets[0].getsockname()[1]
    return service, thread, f"http://127.0.0.1:{port}"


def _script(calls: int) -> list:
    out: list = []
    for _ in range(calls):
        out += [{"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
                {"text": "done"}]
    return out


def _routes(recorded: list) -> list:
    return [entry.get("erpclaw/route") for entry in recorded if isinstance(entry, dict)]


@pytest.mark.parametrize("agent_has_model,expected", [(True, "mock/mock-agent"),
                                                      (False, None)])
def test_a_session_with_no_model_sends_the_agents_model_else_nothing(tmp_path, agent_has_model, expected):
    """The state of the non-interactive ``run`` without ``--model``: the session is made with no model and none is
    switched in (noninteractive.ts:213), so the runner takes the agent's model and the route names that model. With no
    agent model the turn ends with the plain line, and nothing goes to the model or to the books (patch 24)."""
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    recorded: list = []
    service, thread, books_url = _books_stand_in(recorded)
    mock_server, mock_url = mock_model_mod.start(_script(1))
    chat = None
    try:
        cfg = S.render(books_url=books_url, model="mock/mock-agent", mock_url=mock_url)
        cfg["model"] = "mock/mock-small"
        if not agent_has_model:
            del cfg["agents"]["erpclaw"]["model"]
        chat = chatdrive.Chat(chat_path=chat_path, books_url=books_url,
                              books_token="dummy-token", books_today="2026-11-15",
                              trial_dir=str(tmp_path / "trial"), settings=cfg, keep_keys=())
        chat.start()
        status, data = chat._request("POST", "/api/session",
                                     body={"agent": "erpclaw", "location": {"directory": chat._work_dir}},
                                     timeout=60, sid=None)
        assert status == 200, (status, data)
        sid = (data.get("data") or {}).get("id") or data.get("id")
        assert sid, data
        chat.prompt(sid, "How much do our customers owe us in total?")
        chat.wait_idle(sid, 90)
        if agent_has_model:
            assert recorded, "the dummy MCP server saw no tool call"
            assert _routes(recorded) == [expected] * len(recorded), recorded
        else:
            assert recorded == [], recorded
            assert mock_server.requests == [], mock_server.requests
            error = None
            for message in reversed(chat.raw_messages(sid)):
                if isinstance(message, dict) and message.get("type") == "idle":
                    error = message.get("error")
                    break
            assert isinstance(error, dict), chat.raw_messages(sid)[-3:]
            assert error.get("type") == "provider.unavailable", error
            assert error.get("message") == ("The model in your settings cannot be used. "
                                            "Check its name, its provider and its key."), error
    finally:
        if chat is not None:
            chat.stop()
        mock_server.shutdown()
        mock_server.server_close()
        service.should_exit = True
        thread.join(timeout=10)


def test_a_model_change_in_a_session_sends_the_new_route(tmp_path):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    recorded: list = []
    service, thread, books_url = _books_stand_in(recorded)
    mock_server, mock_url = mock_model_mod.start(_script(2))
    chat = None
    try:
        cfg = S.render(books_url=books_url, model="mock/mock-other", mock_url=mock_url)
        chat = chatdrive.Chat(chat_path=chat_path, books_url=books_url,
                              books_token="dummy-token", books_today="2026-11-15",
                              trial_dir=str(tmp_path / "trial"), settings=cfg, keep_keys=())
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        chat.prompt(sid, "How much do our customers owe us in total?")
        chat.wait_idle(sid, 90)
        assert _routes(recorded) == ["mock/mock-small"], recorded
        status, _ = chat._request("POST", f"/api/session/{sid}/model",
                                  body={"model": {"providerID": "mock", "id": "mock-other"}},
                                  timeout=30, sid=sid)
        assert status in (200, 204), status
        chat.prompt(sid, "And now, how much do our customers owe us?")
        chat.wait_idle(sid, 90)
        assert _routes(recorded) == ["mock/mock-small", "mock/mock-other"], recorded
    finally:
        if chat is not None:
            chat.stop()
        mock_server.shutdown()
        mock_server.server_close()
        service.should_exit = True
        thread.join(timeout=10)
