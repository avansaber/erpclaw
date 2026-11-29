"""A skip in the smoke step of a real build is a failure.

With ``--real-build`` (as ``chatside/build.sh`` calls the smoke), a program
whose ``debug paths config`` fails makes the smoke fail and name the skipped
checks. Without the flag the stand-in skips stay as today. A binary for
another system still gets the static check only, even with the flag.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model  # noqa: E402
from chatside import settings as chat_settings  # noqa: E402
from chatside import smoke as smoke_mod  # noqa: E402

SMOKE = REPO / "chatside" / "smoke.py"
BUILD = REPO / "chatside" / "build.sh"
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
        print({never!r}, file=sys.stderr)
        return 1
    if argv[1] == "serve":
        port = argv[argv.index("--port") + 1]
        try:
            server = ThreadingHTTPServer(("127.0.0.1", int(port)), _Handler)
        except OSError:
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


def _standin(path: Path) -> Path:
    path.write_text(
        STANDIN.format(python=sys.executable, marker=UA_MARKER, never=NEVER_UPDATES),
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _run_smoke(prog: Path, work: Path, *extra: str):
    env = dict(os.environ)
    env["STANDIN_MODE"] = "good"
    return subprocess.run(
        [sys.executable, str(SMOKE), str(prog), "--work", str(work), *extra],
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
        cwd=REPO,
    )


def test_without_flag_a_standin_skips_as_today(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    r = _run_smoke(prog, tmp_path / "trial")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "smoke: PASS" in r.stdout
    assert "config folder: skipped" in r.stdout
    assert "our own system text skipped" in r.stdout
    assert "openrouter: skipped" in r.stdout


def test_real_build_fails_and_names_the_skipped_checks(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    r = _run_smoke(prog, tmp_path / "trial", "--real-build")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "FAIL" in r.stdout
    lowered = r.stdout.lower()
    assert "config folder" in lowered
    assert "system text" in lowered
    assert "openrouter" in lowered


def test_foreign_binary_still_skips_with_real_build(tmp_path):
    prog = tmp_path / "erpclaw-standin.exe"
    prog.write_bytes(b"MZ" + b"\x00" * 62 + UA_MARKER.encode() + b"\x00" * 64)
    prog.chmod(0o755)
    r = _run_smoke(prog, tmp_path / "trial", "--real-build")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "static checks only" in r.stdout


def test_build_passes_real_build_to_the_smoke(tmp_path):
    text = BUILD.read_text(encoding="utf-8")
    smoke_lines = [line for line in text.splitlines() if "smoke.py" in line]
    assert smoke_lines, "no smoke.py call in chatside/build.sh"
    assert any("--real-build" in line and '"$DEST"' in line for line in smoke_lines)


def test_check_config_folder_real_build_fails_directly(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    trial = str(tmp_path / "trial")
    env = chat_settings.trial_env(trial)
    lines: list = []
    try:
        smoke_mod.check_config_folder(str(prog), env, trial, lines.append, real_build=True)
    except smoke_mod.SmokeFail as exc:
        lowered = str(exc).lower()
        assert "config folder" in lowered
        assert "system text" in lowered
        assert "openrouter" in lowered
    else:
        raise AssertionError("check_config_folder with real_build passed on no debug paths")
    lines.clear()
    assert smoke_mod.check_config_folder(str(prog), env, trial, lines.append) is False
    assert any("skipped" in line for line in lines)


def test_check_serve_real_build_fails_on_standin(tmp_path):
    prog = _standin(tmp_path / "erpclaw-standin")
    trial = str(tmp_path / "trial")
    env = chat_settings.trial_env(trial)
    recorder = smoke_mod._Recorder(("127.0.0.1", 0))
    proxy_thread = threading.Thread(target=recorder.serve_forever, daemon=True)
    proxy_thread.start()
    proxy_url = f"http://127.0.0.1:{recorder.server_address[1]}"
    instruction_url = smoke_mod._InstructionURL(("127.0.0.1", 0))
    url_thread = threading.Thread(target=instruction_url.serve_forever, daemon=True)
    url_thread.start()
    rules_url = f"http://127.0.0.1:{instruction_url.server_address[1]}/rules.md"
    mock, mock_url = mock_model.start([{"text": smoke_mod.MOCK_TEXT}, {"text": smoke_mod.OPENROUTER_TEXT}])
    try:
        system_text = (REPO / "chatside" / "system.md").read_text(encoding="utf-8")
        smoke_mod._plant_instructions(trial, env)
        config = chat_settings.render(
            books_url="http://127.0.0.1:9/",
            model="mock/mock-small",
            mock_url=mock_url,
        )
        config["instructions"] = [
            os.path.join(trial, "project-rules.md"),
            rules_url,
        ]
        config["providers"]["openrouter"]["settings"]["baseURL"] = mock_url + "/v1"
        work = os.path.join(trial, "work")
        with open(os.path.join(work, "opencode.json"), "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2)
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        env["http_proxy"] = proxy_url
        env["https_proxy"] = proxy_url
        env["NO_PROXY"] = "127.0.0.1,localhost,::1"
        env["no_proxy"] = "127.0.0.1,localhost,::1"
        env["OPENCODE_PASSWORD"] = "smoke-test-password"
        env["ERPCLAW_BOOKS_TOKEN"] = "smoke-dummy-token"
        env["ERPCLAW_TODAY"] = "2026-11-18"
        env["TZ"] = "UTC"
        lines: list = []
        try:
            smoke_mod.check_serve(
                str(prog), env, recorder, trial, mock, lines.append,
                is_real=False,
                instruction_url=instruction_url,
                system_text=system_text,
                real_build=True,
            )
        except smoke_mod.SmokeFail as exc:
            lowered = str(exc).lower()
            assert "system text" in lowered
            assert "openrouter" in lowered
        else:
            raise AssertionError("check_serve with real_build passed on a stand-in")
    finally:
        try:
            mock.shutdown()
        except (OSError, ValueError):
            pass
        try:
            mock.server_close()
        except (OSError, ValueError):
            pass
        try:
            recorder.shutdown()
        except (OSError, ValueError):
            pass
        try:
            recorder.server_close()
        except (OSError, ValueError):
            pass
        try:
            instruction_url.shutdown()
        except (OSError, ValueError):
            pass
        try:
            instruction_url.server_close()
        except (OSError, ValueError):
            pass
