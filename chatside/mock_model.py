"""A stand-in for a model service. Standard library only."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if urlparse(self.path).path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8") if raw else "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_response(400)
            self.end_headers()
            return
        server = self.server
        with server.lock:
            server.requests.append(body)
            if server.record_path is not None:
                with open(server.record_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(body) + "\n")
            if server.script_index < len(server.script):
                step = server.script[server.script_index]
            else:
                step = {"text": "done"}
            if isinstance(step, dict) and "loop" in step:
                # A model that loops: {"loop": <call>,
                # "text": ...} makes the same call on every request and
                # stays the current step. A request that turns the tools
                # off (tool_choice "none") gets its text, and the script
                # moves on.
                tools_off = isinstance(body, dict) and body.get("tool_choice") == "none"
                if tools_off:
                    step = {"text": step.get("text", "done")}
                    server.script_index += 1
                else:
                    step = {"call": step["loop"]}
            else:
                server.script_index += 1
            if isinstance(step, dict) and "call" in step:
                server.call_counter += 1
                call_id = f"call_{server.call_counter}"
            else:
                call_id = ""
        model = body.get("model", "mock-small") if isinstance(body, dict) else "mock-small"
        if isinstance(step, dict) and "call" in step:
            call = step["call"] or {}
            name = call.get("name", "")
            args = call.get("arguments", {})
            if isinstance(args, dict):
                arg_text = json.dumps(args)
            elif isinstance(args, str):
                arg_text = args
            else:
                arg_text = json.dumps(args)
            first_delta = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": arg_text},
                    }
                ],
            }
            second_reason = "tool_calls"
        else:
            text = step.get("text", "done") if isinstance(step, dict) else "done"
            first_delta = {"role": "assistant", "content": text}
            second_reason = "stop"
        base = {"id": "mock-1", "object": "chat.completion.chunk", "created": 0, "model": model}
        chunk1 = dict(base, choices=[{"index": 0, "delta": first_delta, "finish_reason": None}])
        chunk2 = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": second_reason}])
        chunk3 = dict(
            base,
            choices=[],
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )
        payload = (
            f"data: {json.dumps(chunk1)}\n\n"
            f"data: {json.dumps(chunk2)}\n\n"
            f"data: {json.dumps(chunk3)}\n\n"
            "data: [DONE]\n\n"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args) -> None:  # keep test output clean
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, script, record_path) -> None:
        super().__init__(addr, _Handler)
        self.script = list(script)
        self.script_index = 0
        self.call_counter = 0
        self.requests: list = []
        self.record_path = record_path
        self.lock = threading.Lock()


def start(script, record_path=None):
    """Start the stand-in on a free port of 127.0.0.1 in a thread."""
    server = _Server(("127.0.0.1", 0), list(script), record_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"
