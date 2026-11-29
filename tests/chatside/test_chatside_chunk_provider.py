"""The chat program keeps OpenRouter's per-chunk provider.

At the pin, an assistant message's ``native`` record comes only from
``providerMetadata["openrouter"]`` of the step-finish event, and the OpenAI
chat stream of the OpenRouter route puts nothing there: the ``provider`` field
that OpenRouter sends in each chunk is read by no code, so
``provider`` (``chatdrive.provider_of``) stays null. Patch 06 keeps the name the
chunks give in ``native.provider``. No name keeps nothing, as before; two
different names in one answer keep nothing, which ``provider_of`` reads as not
known.

The runtime tests replay a real recorded OpenRouter stream: the pinned
source's own recording ``openrouter-reasoning.json`` (its chunks name the
provider "Claude Platform on AWS"), read from the opencode source folder at the
pin, never copied. They need ERPCLAW_CHAT_PATH (the built chat program) and the
opencode source folder; without either they skip. ERPCLAW_CHAT_BEFORE_PATH may
name a build without patch 06: the mock route's raw messages of both builds are
then compared.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_chatside_route_header import PIN, _resolve_chat_binary, _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "06-erpclaw-openrouter-chunk-provider.patch"
PATCHES_README = PATCHES / "README.md"
OPENROUTER_FILE = "packages/ai/src/providers/openrouter.ts"
RECORDING = "packages/ai/test/fixtures/recordings/openrouter-reasoning.json"
RECORDED_PROVIDER = "Claude Platform on AWS"
RECORDED_ANSWER = "37887"
OPENROUTER_MODEL = "openrouter/qwen/qwen3.5-9b"


def _patch_files(patch: Path) -> list[str]:
    text = patch.read_text(encoding="utf-8")
    return re.findall(r"^diff --git a/(\S+) b/\S+$", text, flags=re.MULTILINE)


# ---------------------------------------------------------------------------
# The patch file
# ---------------------------------------------------------------------------

def test_patch_exists_and_changes_only_the_openrouter_provider():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    assert _patch_files(PATCH) == [OPENROUTER_FILE]
    stat = subprocess.run(["git", "apply", "--stat", str(PATCH)], cwd=REPO,
                          capture_output=True, text=True, check=True).stdout
    assert OPENROUTER_FILE in stat


def test_patches_readme_names_patch_06():
    lines = [line for line in PATCHES_README.read_text(encoding="utf-8").splitlines()
             if PATCH.name in line]
    assert len(lines) == 1, lines
    assert "provider" in lines[0]


def test_patch_06_comes_last_in_name_order():
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert [n for n in names if n[:2] <= "06"][-1] == PATCH.name


@pytest.fixture(scope="module")
def pinned_files(tmp_path_factory):
    """Every file the patches change, at the pin, with every patch applied in name order."""
    src = _resolve_source_dir()
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    files = sorted({name for patch in patches for name in _patch_files(patch)})
    dst = tmp_path_factory.mktemp("chunk-pinned-files")
    have = subprocess.run(["git", "-C", str(src), "ls-tree", "-r", "--name-only", PIN, "--", *files],
                          capture_output=True, text=True, check=True).stdout.splitlines()
    raw = subprocess.run(["git", "-C", str(src), "archive", PIN, *have],
                         capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        archive.extractall(dst / "pin", filter="data")
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        archive.extractall(dst / "patched", filter="data")
    for patch in patches:
        r = subprocess.run(["git", "apply", str(patch)], cwd=dst / "patched",
                           capture_output=True, text=True)
        assert r.returncode == 0, f"{patch.name} does not apply after the ones before it: {r.stderr}"
    return dst


def test_the_pin_reads_no_chunk_provider(pinned_files):
    text = (pinned_files / "pin" / OPENROUTER_FILE).read_text(encoding="utf-8")
    assert "  stream: OpenAIChat.protocol.stream,\n" in text
    assert "chunkProvider" not in text


def test_the_patch_wraps_only_the_openrouter_chat_stream(pinned_files):
    text = (pinned_files / "patched" / OPENROUTER_FILE).read_text(encoding="utf-8")
    assert "stream: chunkProviderStream(OpenAIChat.protocol.stream)," in text
    # The OpenRouter responses route keeps its own stream.
    assert "stream: OpenResponses.protocol.stream," in text
    # Only the step-finish event gains the name, under the route's metadata key.
    assert 'event.type === "step-finish"' in text
    assert "state.chat.providerMetadataKey" in text


# ---------------------------------------------------------------------------
# The built program, on a stand-in that replays a recorded OpenRouter stream
# ---------------------------------------------------------------------------

def _recorded_stream() -> str:
    src = _resolve_source_dir()
    r = subprocess.run(["git", "-C", str(src), "show", f"{PIN}:{RECORDING}"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip(f"the recording is absent at the pin: {RECORDING}")
    recording = json.loads(r.stdout)
    interactions = recording["interactions"]
    assert len(interactions) == 1
    assert interactions[0]["request"]["url"].startswith("https://openrouter.ai/api/v1/")
    body = interactions[0]["response"]["body"]
    assert f'"provider":"{RECORDED_PROVIDER}"' in body
    assert "data: [DONE]" in body
    return body


def _chunks(body: str):
    """Each SSE block of the stream, with the decoded chunk when it is one."""
    for block in body.split("\n\n"):
        if block.startswith("data: {"):
            yield block, json.loads(block[len("data: "):])
        else:
            yield block, None


def _rewrite(body: str, change) -> str:
    """The stream with each chunk passed through ``change(index, chunk)``."""
    out = []
    index = 0
    for block, chunk in _chunks(body):
        if chunk is None:
            out.append(block)
            continue
        change(index, chunk)
        index += 1
        out.append("data: " + json.dumps(chunk, ensure_ascii=False, separators=(",", ":")))
    return "\n\n".join(out)


def _without_provider(body: str) -> str:
    def change(_index, chunk):
        chunk.pop("provider", None)
    stripped = _rewrite(body, change)
    assert '"provider"' not in stripped
    return stripped


def _two_providers(body: str) -> str:
    def change(index, chunk):
        if index >= 2:
            chunk["provider"] = "Amazon Bedrock"
    mixed = _rewrite(body, change)
    assert f'"provider":"{RECORDED_PROVIDER}"' in mixed and '"provider":"Amazon Bedrock"' in mixed
    return mixed


class _Replay(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, stream: str):
        super().__init__(("127.0.0.1", 0), _ReplayHandler)
        self.stream = stream.encode("utf-8")
        self.requests: list = []
        self.lock = threading.Lock()


class _ReplayHandler(BaseHTTPRequestHandler):
    """An OpenAI-compatible stand-in: every chat request gets the recorded stream."""

    def do_POST(self):  # noqa: N802 - the name http.server calls
        if not self.path.endswith("/chat/completions"):
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b""
        with self.server.lock:
            self.server.requests.append(json.loads(raw or b"{}"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(self.server.stream)))
        self.end_headers()
        self.wfile.write(self.server.stream)
        self.wfile.flush()

    def log_message(self, *args):
        pass


def _start(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def _turn(chat_path: str, trial_dir: Path, cfg: dict, model: dict) -> list:
    """One sentence in a new session; every raw message of the session after the turn."""
    from tests.support import chatdrive

    chat = chatdrive.Chat(chat_path=chat_path, books_url=__import__("tests.books_standin", fromlist=["url"]).url(),
                          books_token="dummy-token-for-t498-test", books_today="2026-11-15",
                          trial_dir=str(trial_dir), settings=cfg, keep_keys=())
    try:
        chat.start()
        sid = chat.session("owner", model)
        chat.prompt(sid, "Hello.")
        assert chat.wait_idle(sid, 90), "the turn did not end"
        time.sleep(0.5)
        return chat.raw_messages(sid)
    finally:
        chat.stop()


def _openrouter_turn(chat_path: str, tmp_path: Path, stream: str) -> tuple[list, list]:
    server = _Replay(stream)
    url = _start(server)
    try:
        cfg = S.render(books_url=__import__("tests.books_standin", fromlist=["url"]).url(), model=OPENROUTER_MODEL)
        cfg["providers"]["openrouter"]["settings"]["baseURL"] = url + "/v1"
        raw = _turn(chat_path, tmp_path / "trial", cfg,
                    {"providerID": "openrouter", "id": "qwen/qwen3.5-9b"})
        return raw, list(server.requests)
    finally:
        server.shutdown()
        server.server_close()


def _assistants(raw: list) -> list[dict]:
    found = [m for m in raw if isinstance(m, dict) and m.get("type") == "assistant"]
    assert found, f"no assistant message: {raw}"
    return found


def _answer_arrived(assistants: list[dict]) -> bool:
    for message in assistants:
        for part in message.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "text" \
                    and RECORDED_ANSWER in (part.get("text") or ""):
                return True
    return False


def test_built_program_keeps_the_recorded_chunk_provider(tmp_path):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    stream = _recorded_stream()
    raw, requests = _openrouter_turn(chat_path, tmp_path, stream)
    assert any(r.get("model") == "qwen/qwen3.5-9b" for r in requests), requests
    assistants = _assistants(raw)
    assert _answer_arrived(assistants), assistants
    for message in assistants:
        assert message.get("native") == {"provider": RECORDED_PROVIDER}, message
    assert chatdrive.provider_of(raw) == RECORDED_PROVIDER


def test_built_program_keeps_nothing_when_no_chunk_names_a_provider(tmp_path):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    raw, _ = _openrouter_turn(chat_path, tmp_path, _without_provider(_recorded_stream()))
    assistants = _assistants(raw)
    assert _answer_arrived(assistants), assistants
    for message in assistants:
        assert "native" not in message, message
    assert chatdrive.provider_of(raw) is None


def test_built_program_keeps_nothing_when_the_chunks_name_two_providers(tmp_path):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    raw, _ = _openrouter_turn(chat_path, tmp_path, _two_providers(_recorded_stream()))
    assistants = _assistants(raw)
    assert _answer_arrived(assistants), assistants
    for message in assistants:
        assert "native" not in message, message
    assert chatdrive.provider_of(raw) is None


def _mock_turn(chat_path: str, trial_dir: Path) -> list:
    server, mock_url = mock_model_mod.start([{"text": "done"}])
    try:
        cfg = S.render(books_url=__import__("tests.books_standin", fromlist=["url"]).url(), model="mock/mock-small", mock_url=mock_url)
        return _turn(chat_path, trial_dir, cfg, {"providerID": "mock", "id": "mock-small"})
    finally:
        server.shutdown()
        server.server_close()


_IDS = re.compile(r"^(ses|msg|prt|evt|call)_[A-Za-z0-9]+$")


def _shape(value):
    """The raw messages with ids, times and other per-run values masked."""
    if isinstance(value, dict):
        return {key: ("<time>" if key in ("time", "created", "completed", "updated") else _shape(item))
                for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(item) for item in value]
    if isinstance(value, str) and _IDS.match(value):
        return "<id>"
    if isinstance(value, str) and value.startswith(("/", "C:\\")):
        return "<path>"
    return value


def test_built_program_mock_route_keeps_no_provider(tmp_path):
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    raw = _mock_turn(chat_path, tmp_path / "trial")
    assistants = _assistants(raw)
    for message in assistants:
        assert "native" not in message, message
    assert chatdrive.provider_of(raw) is None


def test_built_program_mock_route_raw_messages_match_the_build_before(tmp_path):
    raw_before = os.environ.get("ERPCLAW_CHAT_BEFORE_PATH")
    if not raw_before:
        pytest.skip("ERPCLAW_CHAT_BEFORE_PATH is not set: no build without patch 06 to compare")
    if not Path(raw_before).is_file():
        pytest.skip(f"ERPCLAW_CHAT_BEFORE_PATH is not a file: {raw_before}")
    chat_path = _resolve_chat_binary()
    before = _mock_turn(raw_before, tmp_path / "before")
    after = _mock_turn(chat_path, tmp_path / "after")
    assert _shape(after) == _shape(before)
