"""The smoke test's own logic, run with a stand-in program.

No build: a small stand-in plays the built chat program (``upgrade`` fails
at once, ``serve`` answers the few API calls, the stand-in model is called
like the real program calls it). One stand-in phones home through the proxy
to prove the recorder catches it.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import smoke as smoke_mod  # noqa: E402

SMOKE = REPO / "chatside" / "smoke.py"
NEVER_UPDATES = "ERPClaw never updates itself. Updates come only from our own build."
UA_MARKER = "opencode/erpclaw/0.0.0-standin/cli"

STANDIN = """#!{python}
# A stand-in for the built chat program. User agent marker: {marker}
import json
import os
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

MODE = os.environ.get("STANDIN_MODE", "good")


class _Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length:
            self.rfile.read(length)
        if path == "/api/session":
            self._json({{"data": {{"id": "ses_standin"}}}})
        elif path == "/api/session/ses_standin/prompt":
            with open(os.path.join(os.getcwd(), "opencode.json"), encoding="utf-8") as handle:
                base = json.load(handle)["providers"]["mock"]["settings"]["baseURL"]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({{}}))
            request = urllib.request.Request(
                base + "/chat/completions",
                data=b"{{}}",
                headers={{"Content-Type": "application/json"}},
            )
            try:
                opener.open(request, timeout=10).read()
            except Exception as exc:
                self._json({{"error": str(exc)}}, code=500)
                return
            self._json({{}})
        else:
            self._json({{}}, code=404)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/session/ses_standin/message":
            self._json([{{"role": "assistant", "content": "smoke test done"}}])
        else:
            self._json({{}}, code=404)

    def log_message(self, *args):
        pass


def main(argv):
    if argv[1] == "upgrade":
        if MODE == "upgrade_ok":
            print("stand-in upgraded")
            return 0
        if MODE == "hang_upgrade":
            import time as _time
            _time.sleep(300)
            return 1
        print({never!r}, file=sys.stderr)
        return 1
    if argv[1] == "serve":
        port = argv[argv.index("--port") + 1]
        if MODE == "leaky":
            try:
                urllib.request.urlopen("http://opencode.ai/update/api/", timeout=10).read()
            except Exception:
                pass
        try:
            server = ThreadingHTTPServer(("127.0.0.1", int(port)), _Handler)
        except OSError:
            if os.environ.get("STANDIN_MAPS", "off") == "on":
                print("ServeError: \\n    at F (../../node_modules/.bun/x/dist/Y.js:1:2)",
                      file=sys.stderr)
            else:
                print("ServeError: \\n    at F (/$bunfs/root/chunk-x.js:1:2)", file=sys.stderr)
            return 1
        data = os.path.join(os.environ["XDG_DATA_HOME"], "opencode")
        os.makedirs(data, exist_ok=True)
        open(os.path.join(data, "opencode-erpclaw.db"), "w").close()
        print(f"server listening on http://127.0.0.1:{{port}}", flush=True)
        server.serve_forever()
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
"""


def _standin(path: Path, marker: str = UA_MARKER) -> Path:
    path.write_text(
        STANDIN.format(python=sys.executable, marker=marker, never=NEVER_UPDATES),
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _run_standin(prog: Path, work: Path, mode: str, extra_env: dict | None = None):
    env = dict(os.environ)
    env["STANDIN_MODE"] = mode
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SMOKE), str(prog), "--work", str(work)],
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
        cwd=REPO,
    )


def test_good_standin_passes(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    r = _run_standin(prog, tmp_path / "trial", "good")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "smoke: PASS" in r.stdout
    assert "database opencode-erpclaw.db" in r.stdout
    assert UA_MARKER in r.stdout
    assert "source maps: off" in r.stdout
    assert "no request in the record" in r.stdout


def test_leaky_standin_fails_on_the_record(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    r = _run_standin(prog, tmp_path / "trial", "leaky")
    assert r.returncode == 1, r.stdout
    assert "FAIL" in r.stdout
    assert "network calls" in r.stdout or "called out" in r.stdout


def test_upgrade_must_fail(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    r = _run_standin(prog, tmp_path / "trial", "upgrade_ok")
    assert r.returncode == 1, r.stdout
    assert "upgrade passed" in r.stdout


def test_hanging_upgrade_fails_within_a_minute(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    start = time.monotonic()
    r = _run_standin(prog, tmp_path / "trial", "hang_upgrade")
    assert r.returncode == 1, r.stdout
    assert "at once" in r.stdout
    assert time.monotonic() - start < 60


def test_user_agent_must_name_our_channel(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin", marker="opencode/local/0.0.0-x/cli")
    r = _run_standin(prog, tmp_path / "trial", "good")
    assert r.returncode == 1, r.stdout
    assert "channel" in r.stdout


def test_missing_user_agent_fails(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin", marker="no-agent-here")
    r = _run_standin(prog, tmp_path / "trial", "good")
    assert r.returncode == 1, r.stdout
    assert "user agent" in r.stdout


def test_mapped_stack_fails(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    r = _run_standin(prog, tmp_path / "trial", "good", {"STANDIN_MAPS": "on"})
    assert r.returncode == 1, r.stdout
    assert "source maps" in r.stdout


def test_foreign_binary_gets_the_static_checks_only(tmp_path):
    prog = tmp_path / "erpclaw-standin.exe"
    prog.write_bytes(b"MZ" + b"\x00" * 62 + UA_MARKER.encode() + b"\x00" * 64)
    prog.chmod(0o755)
    r = _run_standin(prog, tmp_path / "trial", "good")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "static checks only" in r.stdout


def test_foreign_binary_with_the_wrong_channel_fails(tmp_path):
    prog = tmp_path / "erpclaw-standin.exe"
    prog.write_bytes(b"MZ" + b"\x00" * 62 + b"opencode/local/0.0.0-x/cli" + b"\x00" * 64)
    prog.chmod(0o755)
    r = _run_standin(prog, tmp_path / "trial", "good")
    assert r.returncode == 1, r.stdout
    assert "channel" in r.stdout


def test_is_foreign_magics(monkeypatch):
    assert smoke_mod._is_foreign.__doc__
    import tempfile

    # The cases are those of a Linux machine on x86_64, wherever the test runs.
    sys.path.insert(0, str(REPO / "tests" / "chatside"))
    from test_smoke_machine import _on

    _on(monkeypatch, "linux-x64")

    with tempfile.TemporaryDirectory() as tmp:
        cases = {
            "win": (b"MZ" + b"\x90" * 10, True),
            "mac": (b"\xcf\xfa\xed\xfe" + b"\x00" * 10, True),
            "elf": (b"\x7fELF" + b"\x00" * 10, False),
            "script": (b"#!/bin/sh\n", False),
        }
        for name, (magic, want) in cases.items():
            path = os.path.join(tmp, name)
            with open(path, "wb") as handle:
                handle.write(magic)
            assert smoke_mod._is_foreign(path) is want, name


def test_refused_external_picks_opencode_hosts():
    rows = [
        {"method": "POST", "target": "http://127.0.0.2:1/v1/x", "host": "127.0.0.2:1", "user_agent": ""},
        {"method": "CONNECT", "target": "opencode.ai:443", "host": "", "user_agent": ""},
        {"method": "GET", "target": "https://models.opencode.ai/x", "host": "", "user_agent": ""},
    ]
    assert smoke_mod._refused_external(rows) == rows[1:]
