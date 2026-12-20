"""One shared stand-in books server for the chat-side and seeded-database runs.

Since patch 22's "failed" outcome ends a session's first turn with the
plain line before any model call, a test that wants its turn to reach
the model must point the books at an address where something listens.
This helper is that address: one stand-in books MCP server for the test
process, started on the first call of ``url()`` and stopped at exit, so
a call on one line is enough.

The smoke's rules: it listens on 127.0.0.1 only, on port 0 (the system
picks the port), it is stopped in a ``finally``, it serves one harmless
read-only tool, and it never writes. It keeps no session and checks no
token. It stands alone: only the standard library.
"""
from __future__ import annotations

import atexit
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MCP_PATH = "/mcp"
# The one tool: it reads nothing and writes nothing.
TOOL = {
    "name": "standin_ping",
    "description": "Answers with a fixed line. Reads nothing and changes nothing.",
    "inputSchema": {"type": "object", "properties": {}},
    "annotations": {"readOnlyHint": True, "destructiveHint": False},
}
TOOL_TEXT = "pong"
# Patch 41 asks the books before every model request whether a live consent
# covers the request's route: the books call ``check_consent``, never offered
# to the model, so it is not in the tool list. The stand-in books stand for
# books that need no consent, so they answer live, as the books server does
# there (the same answer as chatside/smoke.py and tests/chatside/consent_stand_in.py).
CONSENT_CHECK = "check_consent"
CONSENT_LIVE = {"kind": "consent", "consent": "live"}
# Used only when the client's initialize names no protocol version.
PROTOCOL = "2025-06-18"


class _Books(ThreadingHTTPServer):
    """A stand-in books server: MCP over Streamable HTTP, JSON answers only.

    It answers ``initialize``, ``ping``, ``tools/list`` (one harmless tool)
    and ``tools/call`` (a fixed line; the unlisted consent check answers
    live), takes notifications with 202, and
    refuses the event stream (GET) and session end (DELETE) with 405, as the
    protocol allows. Bind it to 127.0.0.1 with port 0, so the system picks
    a free port.
    """

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr) -> None:
        super().__init__(addr, _BooksHandler)


class _BooksHandler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload=None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(code)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        if code == 405:
            self.send_header("Allow", "POST")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    @staticmethod
    def _answer(message: dict) -> dict:
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        reply: dict = {"jsonrpc": "2.0", "id": message.get("id")}
        if method == "initialize":
            version = params.get("protocolVersion")
            reply["result"] = {
                "protocolVersion": version if isinstance(version, str) and version else PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "books-standin", "version": "0"},
            }
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [TOOL]}
        elif method == "tools/call" and params.get("name") == TOOL["name"]:
            reply["result"] = {"content": [{"type": "text", "text": TOOL_TEXT}], "isError": False}
        elif method == "tools/call" and params.get("name") == CONSENT_CHECK:
            reply["result"] = {"content": [{"type": "text", "text": json.dumps(CONSENT_LIVE)}], "isError": False}
        else:
            reply["error"] = {"code": -32601, "message": f"not offered by the stand-in books: {method}"}
        return reply

    def do_POST(self) -> None:  # noqa: N802 - the base class's name
        if urllib.parse.urlparse(self.path).path != MCP_PATH:
            self._send(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send(400, {"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "parse error"}})
            return
        batch = isinstance(body, list)
        messages = [m for m in (body if batch else [body]) if isinstance(m, dict)]
        # Notifications and responses carry no id that wants an answer.
        answers = [self._answer(m) for m in messages if "method" in m and m.get("id") is not None]
        if not answers:
            self._send(202)
        else:
            self._send(200, answers if batch else answers[0])

    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        self._send(405)

    def do_DELETE(self) -> None:  # noqa: N802 - the base class's name
        self._send(405)

    def log_message(self, *args) -> None:  # keep the output clean
        pass


_lock = threading.Lock()
_server: _Books | None = None


def _stop() -> None:
    """Stop the test process's stand-in, if it was started."""
    global _server
    with _lock:
        server, _server = _server, None
    if server is None:
        return
    try:
        server.shutdown()
    finally:
        server.server_close()


def url() -> str:
    """The stand-in books' base address, starting it on the first call.

    One server for the test process; it is stopped at exit. The chat
    program reads its books tools from ``url() + "/mcp"``.
    """
    global _server
    with _lock:
        if _server is None:
            _server = _Books(("127.0.0.1", 0))
            threading.Thread(target=_server.serve_forever, daemon=True).start()
            atexit.register(_stop)
        return f"http://127.0.0.1:{_server.server_address[1]}"
