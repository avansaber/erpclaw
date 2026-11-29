"""The chat program sends the model route with each MCP request.

Our patch threads the session's model (provider and model id, nothing else)
through the MCP tool call into the request metadata as ``erpclaw/route`` in
``provider/model`` form, so the books server can check the owner's consent
for that route. A request with no route counts as the unknown route.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402

PATCH = REPO / "chatside" / "patches" / "05-erpclaw-route-header.patch"
PATCHES_README = REPO / "chatside" / "patches" / "README.md"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

MCP_FILES = [
    "packages/core/src/tool/mcp.ts",
    "packages/core/src/mcp/index.ts",
    "packages/core/src/mcp/client.ts",
]


def _run(argv, **kwargs):
    r = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    assert r.returncode == 0, f"{' '.join(argv)} failed: {r.stderr.strip()}"
    return r


def test_patch_exists_and_names_the_mcp_files():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert PATCH.name.endswith(".patch")
    assert PATCH.name == "05-erpclaw-route-header.patch"
    r = _run(["git", "apply", "--stat", str(PATCH)], cwd=REPO)
    for name in MCP_FILES:
        assert name in r.stdout, r.stdout


def test_patches_readme_names_the_new_patch():
    text = PATCHES_README.read_text(encoding="utf-8")
    assert PATCH.name in text


def _resolve_source_dir():
    raw = os.environ.get("OPENCODE_SRC_DIR") or str(Path.home() / "v3" / "opencode-src")
    src = Path(raw).expanduser()
    if not src.is_dir():
        pytest.skip(f"opencode source folder is missing: {src}")
    if not (src / ".git").exists():
        pytest.skip(f"opencode source folder is not a git checkout: {src}")
    r = subprocess.run(["git", "-C", str(src), "cat-file", "-t", PIN],
                       capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != "commit":
        pytest.skip(f"pin {PIN} is absent from opencode source folder: {src}")
    return src


@pytest.fixture(scope="module")
def clean_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-route-clean") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    return dst


@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-route-patched") / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    if PATCH.is_file():
        _run(["git", "-C", str(dst), "apply", str(PATCH)])
    return dst


def test_pin_sends_no_route(clean_tree):
    for name in MCP_FILES:
        text = (clean_tree / name).read_text(encoding="utf-8")
        assert "erpclaw/route" not in text, f"pin already sends a route in {name}"


def test_patched_source_sends_provider_and_model_id(patched_tree):
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    tool = (patched_tree / "packages/core/src/tool/mcp.ts").read_text(encoding="utf-8")
    assert "SessionStore" in tool
    assert "providerID" in tool and "${model.providerID}/${model.id}" in tool
    index = (patched_tree / "packages/core/src/mcp/index.ts").read_text(encoding="utf-8")
    assert "readonly route?: string" in index
    client = (patched_tree / "packages/core/src/mcp/client.ts").read_text(encoding="utf-8")
    assert '"erpclaw/route"' in client
    assert '"ai.opencode/sessionID"' in client


def test_patch_applies_after_the_other_patches(tmp_path):
    src = _resolve_source_dir()
    dst = tmp_path / "src"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules"),
                    ignore_dangling_symlinks=True)
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    _run(["git", "-C", str(dst), "reset", "--hard", "--quiet"])
    _run(["git", "-C", str(dst), "clean", "-fdq"])
    patches = sorted((REPO / "chatside" / "patches").glob("*.patch"),
                     key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])


def _resolve_chat_binary():
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_built_program_sends_route_with_each_mcp_request(tmp_path):
    """The built chat program sends mock/mock-small with its tool call.

    Needs ERPCLAW_CHAT_PATH (the built chat program under test). A dummy MCP
    server records the metadata of each tools/call; the mock model answers
    with one books tool call. On the main build the metadata holds no route.
    """
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    recorded: list = []

    from mcp.server.lowlevel import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    async def _list_tools(ctx, params):
        return ListToolsResult(tools=[Tool(
            name="get_metric", title="Get metric",
            description="Get a business figure.",
            input_schema={"type": "object", "properties": {
                "metric": {"type": "string"}}, "required": ["metric"]})])

    async def _call_tool(ctx, params):
        try:
            meta = dict(ctx.meta) if ctx.meta else {}
        except Exception:
            meta = {"unreadable": True}
        recorded.append(meta)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(
                {"kind": "read", "action": "get_metric", "text": "1.00",
                 "data": {"value": "1.00"}, "amounts": [], "source": None}))],
            is_error=False)

    server = Server("dummy", on_list_tools=_list_tools, on_call_tool=_call_tool)
    app = server.streamable_http_app()

    import uvicorn

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    service = uvicorn.Server(config)
    thread = threading.Thread(target=service.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not service.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert service.started, "the dummy MCP server did not start"

    books_url = f"http://127.0.0.1:{port}"
    mock_server, mock_url = mock_model_mod.start([
        {"call": {"name": "books_get_metric",
                  "arguments": {"metric": "receivables"}}},
        {"text": "done"},
    ])
    chat = None
    try:
        trial_dir = str(tmp_path / "trial")
        cfg = S.render(books_url=books_url, model="mock/mock-small",
                       mock_url=mock_url)
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=books_url,
            books_token="dummy-token-for-t418-test",
            books_today="2026-11-15",
            trial_dir=trial_dir,
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})
        chat.prompt(sid, "How much do our customers owe us in total?")
        try:
            chat.wait_idle(sid, 90)
        except Exception:
            pass
        time.sleep(1)
        assert recorded, "the dummy MCP server saw no tool call"
        assert any(isinstance(entry, dict) and entry.get("erpclaw/route") == "mock/mock-small"
                   for entry in recorded), f"no route in recorded metadata: {recorded}"
    finally:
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
        service.should_exit = True
        thread.join(timeout=10)
