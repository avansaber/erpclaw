"""The real send against a local server: statuses, bodies and no redirect."""
from __future__ import annotations

import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.support.ports import closed_port

from erpclaw_core.connector_call import _KeyedRequest, _send_keyed

BIG = 5_000_100


class _Handler(BaseHTTPRequestHandler):
    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with self.server.lock:
            self.server.recordings.append(
                {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})

    def _reply(self, status, body, extra=()):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        for name, value in extra:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._record()
        if self.path == "/ok":
            self._reply(200, '{"ok": true}')
        elif self.path == "/missing":
            self._reply(404, '{"error": "gone"}')
        elif self.path == "/down":
            self._reply(500, "oops")
        elif self.path == "/moved":
            self._reply(302, "moved", [("Location", "/target")])
        elif self.path == "/target":
            self._reply(200, '{"t": 1}')
        elif self.path == "/big":
            self._reply(200, b"x" * BIG)
        else:
            self._reply(404, "no such path")

    def do_POST(self):
        self._record()
        length = int(self.headers.get("Content-Length") or 0)
        self._reply(200, f'{{"got": {length}}}')

    def log_message(self, *args):
        pass


@pytest.fixture
def local():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    server.recordings = []
    server.lock = threading.Lock()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", server.recordings
    server.shutdown()
    thread.join(timeout=10)
    server.server_close()


def _request(url, method="GET", headers=(), body=None):
    return _KeyedRequest(method, url, tuple(headers), body, 10)


def test_statuses_and_bodies(local):
    base, _recordings = local
    assert _send_keyed(_request(base + "/ok")) == (200, b'{"ok": true}')
    assert _send_keyed(_request(base + "/missing")) == (404, b'{"error": "gone"}')
    assert _send_keyed(_request(base + "/down")) == (500, b"oops")


def test_redirect_is_not_followed(local):
    base, recordings = local
    assert _send_keyed(_request(base + "/moved")) == (302, b"moved")
    assert [rec["path"] for rec in recordings] == ["/moved"]


def test_method_headers_and_body_reach_the_server(local):
    base, recordings = local
    status, body = _send_keyed(_request(base + "/echo", "POST", [("Authorization", "Bearer abc"),
                                                                 ("Accept", "application/json"),
                                                                 ("Content-Type", "application/json")],
                                        b'{"a": 1}'))
    assert (status, body) == (200, b'{"got": 8}')
    (rec,) = [rec for rec in recordings if rec["path"] == "/echo"]
    assert rec["method"] == "POST"
    assert rec["headers"]["Authorization"] == "Bearer abc"
    assert rec["headers"]["Accept"] == "application/json"
    assert rec["body"] == b'{"a": 1}'


def test_large_body_is_capped(local):
    base, _recordings = local
    status, body = _send_keyed(_request(base + "/big"))
    assert status == 200
    assert len(body) == 5_000_000 + 1


def test_refused_connection_raises(request):
    port = closed_port(request)
    with pytest.raises(urllib.error.URLError):
        _send_keyed(_request(f"http://127.0.0.1:{port}/ok"))
