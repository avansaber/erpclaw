"""A stop of the books server ends its open event streams itself, and a real error is still printed.

A chat that stays open holds an event stream of the tool server. Ctrl and C stops the web server; the stream ends
with its last empty part, the person's side reads a whole answer, and the web server prints no error for it. An
error that a program raises, or an answer (plain, or an event stream) that a program leaves open while the server
does not stop, is still printed.
"""
from __future__ import annotations

import http.client
import json
import logging
import signal
import socket
import threading
import time
from contextlib import contextmanager

import pytest
import uvicorn
from sse_starlette.sse import AppStatus

from erpclaw_books_server.app import build_app, ends_event_streams
from erpclaw_core import administration
from test_books_server_helpers import make_settings

NOT_COMPLETED = "ASGI callable returned without completing response."
RAISED = "Exception in ASGI application"


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextmanager
def _serving(app, port: int, monkeypatch, lifespan: str = "auto"):
    """The web server on `app`, in a thread, with what it prints on its error log."""
    monkeypatch.setattr(AppStatus, "should_exit", False)  # a stop below sets it; it is put back after the test
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", lifespan=lifespan))
    lines = _Lines()
    logging.getLogger("uvicorn.error").addHandler(lines)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        yield server, lines.lines
    finally:
        server.should_exit = True
        thread.join(timeout=20)
        logging.getLogger("uvicorn.error").removeHandler(lines)
        assert not thread.is_alive(), "the server did not stop"


def _post(port: int, body: dict, headers: dict):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    conn.request("POST", "/mcp", body=json.dumps(body),
                 headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                          **headers})
    response = conn.getresponse()
    response.read()
    return response


def test_ctrl_and_c_ends_an_open_event_stream_without_an_error(engine, monkeypatch):
    with engine.begin() as conn:
        token = administration.issue_token(conn, "owner")
    port = _free_port()
    built = build_app(engine, settings=make_settings(listen=f"127.0.0.1:{port}", host="127.0.0.1", port=port,
                                                     public_url=f"http://127.0.0.1:{port}"))
    auth = {"Authorization": f"Bearer {token}"}
    with _serving(built.app, port, monkeypatch) as (server, lines):
        hello = _post(port, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                        "clientInfo": {"name": "probe", "version": "0"}}}, auth)
        assert hello.status == 200
        session = {**auth, "mcp-session-id": hello.getheader("mcp-session-id")}
        assert _post(port, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session).status == 202

        # the open stream of a chat that stays open
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", "/mcp", headers={"Accept": "text/event-stream", **session})
        stream = conn.getresponse()
        assert stream.status == 200 and stream.getheader("content-type").startswith("text/event-stream")
        read: dict = {}

        def reader():
            try:
                read["body"] = stream.read()
            except Exception as exc:  # noqa: BLE001 (what the person's side met is the finding)
                read["error"] = repr(exc)

        reading = threading.Thread(target=reader, daemon=True)
        reading.start()
        time.sleep(0.3)
        assert reading.is_alive()

        server.handle_exit(signal.SIGINT, None)  # Ctrl and C, as the signal handler of the web server calls it
        reading.join(timeout=20)
        assert not reading.is_alive(), "the stream stayed open at the stop"
    assert "error" not in read, read  # a whole answer: the stream ended with its last part
    assert not any(NOT_COMPLETED in line for line in lines), lines
    assert not any(RAISED in line for line in lines), lines


async def _broken_stream(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
    await send({"type": "http.response.body", "body": b"data: one\n\n", "more_body": True})
    raise RuntimeError("the stream broke")


async def _plain_left_open(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"half", "more_body": True})


async def _stream_left_open(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
    await send({"type": "http.response.body", "body": b"data: one\n\n", "more_body": True})


@pytest.mark.parametrize("app,printed", [(_broken_stream, RAISED), (_plain_left_open, NOT_COMPLETED),
                                         (_stream_left_open, NOT_COMPLETED)],
                         ids=["raised", "plain-left-open", "stream-left-open-with-no-stop"])
def test_a_real_error_is_still_printed(monkeypatch, app, printed):
    port = _free_port()
    with _serving(ends_event_streams(app), port, monkeypatch, lifespan="off") as (_server, lines):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        conn.request("GET", "/")
        with pytest.raises(http.client.IncompleteRead):
            conn.getresponse().read()
        deadline = time.monotonic() + 10
        while not any(printed in line for line in lines):
            assert time.monotonic() < deadline, lines
            time.sleep(0.05)
