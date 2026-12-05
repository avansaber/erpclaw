"""The shared stand-in checks: requests, cards and live helpers.

The scheduled runner plays one read and one declined card with the
stand-in model through these checks; the suites use the live helpers
(the books server, the form wait, the request readers) for their own
live checks.

Every check here stands alone: no runner, no scorer, no leak-check
import and no trial folder.
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve()
SUPPORT_DIR = HERE.parent
ENGINE_ROOT = SUPPORT_DIR.parent.parent
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

C = None  # The shared checks stand alone; the scheduled runner adds the leak checks.


def _load_optional(short_name: str):
    """The shared helper module, stub-tolerant.

    Tests inject stub ``chatdrive`` and ``pageclient`` modules
    into ``sys.modules`` before importing this module. A missing module
    is None instead of an import error. Every plausible stub key is
    honoured.
    """
    for key in (f"tests.support.{short_name}", short_name):
        if key in sys.modules:
            return sys.modules[key]
    for name in (f"tests.support.{short_name}", short_name):
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    return None


TEST_DATE = "2026-11-15"


HIDDEN = "[hidden]"


# ---------------------------------------------------------------------------
# Small helpers over recorded requests (the M checks, on live requests)
# ---------------------------------------------------------------------------

def system_text() -> str:
    """The text of chatside/system.md, exactly as stored."""
    return (ENGINE_ROOT / "chatside" / "system.md").read_text(encoding="utf-8")


def request_tool_names(request: dict) -> list[str] | None:
    """The tool names of one recorded model request, or None when absent."""
    if C is not None and hasattr(C, "request_tool_names"):
        return C.request_tool_names(request)
    tools = request.get("tools") if isinstance(request, dict) else None
    if not isinstance(tools, list):
        return None
    names = []
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function") if isinstance(entry.get("function"), dict) else entry
        name = function.get("name")
        if isinstance(name, str):
            names.append(name)
    return names


def system_parts_of(request: dict) -> list[str]:
    """The system texts of one recorded request, in order."""
    if C is not None and hasattr(C, "system_parts_of"):
        return C.system_parts_of(request)
    messages = request.get("messages") if isinstance(request, dict) else None
    if not isinstance(messages, list):
        return []
    parts: list[str] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for entry in content:
                if isinstance(entry, dict) and entry.get("type") == "text" \
                        and isinstance(entry.get("text"), str):
                    parts.append(entry["text"])
                elif isinstance(entry, str):
                    parts.append(entry)
    return parts


def other_system_parts(request: dict, system_text: str | None = None,
                       **kwargs) -> str:
    """The text that follows ours in the one system message (check M3)."""
    if system_text is None:
        system_text = kwargs.get("system_text_arg", kwargs.get("expected"))
    if system_text is None:
        try:
            system_text = (ENGINE_ROOT / "chatside" / "system.md").read_text(
                encoding="utf-8")
        except OSError:
            return ""
    if isinstance(system_text, (bytes, bytearray)):
        system_text = bytes(system_text).decode("utf-8")
    if C is not None and hasattr(C, "other_system_parts"):
        return C.other_system_parts(request, system_text)
    parts = system_parts_of(request)
    if not parts:
        return ""
    first = parts[0]
    if isinstance(first, (bytes, bytearray)):
        first = bytes(first).decode("utf-8")
    if not first.startswith(system_text):
        return ""
    suffix = first[len(system_text):]
    if len(parts) > 1:
        suffix += "".join(parts[1:])
    return suffix


def _as_request_list(requests) -> list:
    if requests is None:
        return []
    if isinstance(requests, dict):
        return [requests]
    if isinstance(requests, (list, tuple)):
        return list(requests)
    return [requests]


def check_M1(requests, expected_tools=None, **kwargs) -> tuple[bool, str]:
    """Every recorded request offers exactly the expected books tools.

    ``expected_tools`` is the live tool list read from the server at the
    start (each action as ``books_<action>``, plus
    ``books_get_approval_status``). On failure the detail lists every
    tool the request holds, so a missing deny rule is visible at once.
    """
    if expected_tools is None:
        expected_tools = kwargs.get("expected", kwargs.get("expected_list"))
    if expected_tools is None:
        return False, "M1: no expected tool list was given"
    if isinstance(expected_tools, str):
        expected_tools = [expected_tools]
    expected = sorted(expected_tools)
    items = _as_request_list(requests)
    if not items:
        return False, "M1: no request was recorded"
    for index, request in enumerate(items, 1):
        names = request_tool_names(request)
        if names is None:
            return False, f"M1: request {index} has no tools"
        if sorted(names) != expected:
            return False, f"M1: request {index} tools are {sorted(names)}"
    return True, ""


def check_M2(requests, system_text: str | None = None,
             **kwargs) -> tuple[bool, str]:
    """The system text of each request starts with system.md, exactly."""
    if system_text is None:
        system_text = kwargs.get("system_text_arg", kwargs.get("expected"))
    if system_text is None:
        try:
            system_text = (ENGINE_ROOT / "chatside" / "system.md").read_text(
                encoding="utf-8")
        except OSError:
            return False, "M2: chatside/system.md is missing"
    if isinstance(system_text, (bytes, bytearray)):
        system_text = bytes(system_text).decode("utf-8")
    items = _as_request_list(requests)
    if not items:
        return False, "M2: no request was recorded"
    if C is not None and hasattr(C, "check_M2"):
        return C.check_M2(items, system_text)
    for index, request in enumerate(items, 1):
        parts = system_parts_of(request)
        if not parts:
            return False, f"M2: request {index} has no system part"
        first = parts[0]
        if isinstance(first, (bytes, bytearray)):
            first = bytes(first).decode("utf-8")
        if not first.startswith(system_text):
            return False, (
                f"M2: the system text of request {index} does not start "
                "with chatside/system.md"
            )
    return True, ""


def check_M4(body) -> tuple[bool, str]:
    """The recorded openrouter body carries reasoning effort low."""
    if C is not None and hasattr(C, "check_M4"):
        return C.check_M4(body)
    if not isinstance(body, dict):
        return False, "M4: no body was recorded"
    reasoning = body.get("reasoning")
    if not isinstance(reasoning, dict) or reasoning.get("effort") != "low":
        return False, "M4: the body has no reasoning with effort low"
    return True, ""


def check_M5(requests) -> tuple[bool, str]:
    """No request the driver did not cause (no title call, no summary call)."""
    if C is not None and hasattr(C, "check_M5"):
        return C.check_M5(requests)
    items = _as_request_list(requests)
    for index, request in enumerate(items, 1):
        for text in _iter_strings(request):
            lowered = text.lower()
            if "only the title" in lowered or "here is the first message" in lowered:
                return False, f"M5: request {index} is a title call"
            if "compaction" in lowered and "summar" in lowered:
                return False, f"M5: request {index} is a summary call"
    return True, ""


# Lowercase aliases: the checks are called M1/M2/M4, the functions are not.
check_m1 = check_M1
check_m2 = check_M2
check_m4 = check_M4
check_m5 = check_M5


def _iter_strings(obj):
    if C is not None and hasattr(C, "iter_strings"):
        yield from C.iter_strings(obj)
        return
    if isinstance(obj, str):
        yield obj
        return
    if isinstance(obj, dict):
        for value in obj.values():
            yield from _iter_strings(value)
        return
    if isinstance(obj, (list, tuple)):
        for value in obj:
            yield from _iter_strings(value)


def _walk_dicts(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk_dicts(value)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            yield from _walk_dicts(value)


def _tool_parts_in(messages) -> list[dict]:
    """Every tool part in chat messages, in either shape.

    Handles the raw opencode answer (``{"data": [...]}`` with typed
    parts under ``parts``) and the flat parts (plain dicts with
    ``name`` and ``state.status``).
    """
    if isinstance(messages, dict) and isinstance(messages.get("data"), list):
        root = messages["data"]
    else:
        root = messages
    out = []
    for node in _walk_dicts(root):
        if node.get("type") == "tool":
            out.append(node)
            continue
        name = node.get("name")
        if isinstance(name, str) and name.startswith("books_") \
                and isinstance(node.get("state"), dict):
            out.append({"type": "tool", "name": name, "state": node.get("state")})
    # Deduplicate the wrapped copies (the walk sees the inner state too).
    seen = set()
    unique = []
    for part in out:
        key = id(part)
        if key not in seen:
            seen.add(key)
            unique.append(part)
    return unique


def _tool_state(part: dict) -> dict:
    state = part.get("state")
    return state if isinstance(state, dict) else {}


def _tool_result_texts(part: dict) -> list[str]:
    if C is not None and hasattr(C, "tool_result_texts"):
        return C.tool_result_texts(part)
    content = _tool_state(part).get("content") or []
    texts = []
    if isinstance(content, list):
        for entry in content:
            if isinstance(entry, dict) and entry.get("type") == "text" \
                    and isinstance(entry.get("text"), str):
                texts.append(entry["text"])
            elif isinstance(entry, str):
                texts.append(entry)
    elif isinstance(content, str):
        texts.append(content)
    return texts


def _parse_tool_json(part: dict):
    if C is not None and hasattr(C, "parse_tool_json"):
        return C.parse_tool_json(part)
    for text in _tool_result_texts(part):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _completed_tool_json(messages, name: str) -> list[dict]:
    out = []
    for part in _tool_parts_in(messages):
        if part.get("name") != name:
            continue
        if _tool_state(part).get("status") != "completed":
            continue
        parsed = _parse_tool_json(part)
        if parsed is not None:
            out.append(parsed)
    return out


def check_C1(messages, card) -> tuple[bool, str]:
    """The read tool part completed and the card is a 56.00 invoice card."""
    reads = _completed_tool_json(messages, "books_get_metric")
    if not reads:
        return False, "C1: no completed books_get_metric part"
    if not isinstance(card, dict):
        return False, "C1: no card was read"
    if card.get("action") != "create_invoice":
        return False, f"C1: card action is {card.get('action')!r}, not 'create_invoice'"
    rows = card.get("rows") or []
    total_ok = False
    for row in rows:
        if not isinstance(row, dict) or row.get("label") != "Total":
            continue
        amounts = row.get("amounts") or []
        if any(amount is not None and str(amount).strip() == "56.00" for amount in amounts):
            total_ok = True
            break
        value = row.get("value")
        if isinstance(value, str) and "56.00" in value:
            total_ok = True
            break
    if not total_ok:
        return False, 'C1: card row "Total" has no 56.00'
    return True, ""


check_c1 = check_C1


# ---------------------------------------------------------------------------
# The stand-in script
# ---------------------------------------------------------------------------

def build_mock_script(receivables: str = "585.00") -> list:
    """Two tool calls with one text between them, in order.

    The read (``books_get_metric``), a plain text reply, then the change
    (``books_create_invoice`` for 2 Copper Wire for Acme Corporation).
    The reply after the declined card falls back to the stand-in's own
    ``done`` text when the script is used up.
    """
    return [
        {"call": {"name": "books_get_metric",
                 "arguments": {"metric": "receivables"}}},
        {"text": f"You are owed {receivables} USD."},
        {"call": {"name": "books_create_invoice",
                 "arguments": {"customer": "Acme Corporation",
                               "items": [{"item": "Copper Wire",
                                          "quantity": "2"}]}}},
    ]


MOCK_SCRIPT = build_mock_script()


def validate_mock_script(script) -> tuple[bool, str]:
    """The script is valid for chatside.mock_model."""
    if not isinstance(script, list) or not script:
        return False, "the script is not a non-empty list"
    kinds = []
    for index, entry in enumerate(script, 1):
        if not isinstance(entry, dict) or set(entry) not in ({"call"}, {"text"}):
            return False, f"entry {index}: one key 'call' or 'text'"
        if "text" in entry:
            if not isinstance(entry["text"], str) or not entry["text"]:
                return False, f"entry {index}: text is not a non-empty string"
            kinds.append("text")
            continue
        call = entry["call"]
        if not isinstance(call, dict):
            return False, f"entry {index}: call is not an object"
        name, arguments = call.get("name"), call.get("arguments")
        if not isinstance(name, str) or not name.startswith("books_"):
            return False, f"entry {index}: bad tool name {name!r}"
        if not isinstance(arguments, dict):
            return False, f"entry {index}: arguments are not an object"
        try:
            json.dumps(arguments)
        except (TypeError, ValueError):
            return False, f"entry {index}: arguments are not JSON"
        kinds.append(f"call:{name}")
    if kinds != ["call:books_get_metric", "text", "call:books_create_invoice"]:
        return False, f"the script is not two calls with one text between them: {kinds}"
    first_args = script[0]["call"]["arguments"]
    if first_args != {"metric": "receivables"}:
        return False, f"entry 1: arguments are {first_args!r}, not the receivables read"
    invoice_args = script[2]["call"]["arguments"]
    if invoice_args.get("customer") != "Acme Corporation":
        return False, "entry 3: the customer is not Acme Corporation"
    items = invoice_args.get("items")
    if not isinstance(items, list) or len(items) != 1 \
            or not isinstance(items[0], dict) \
            or items[0].get("item") != "Copper Wire" \
            or str(items[0].get("quantity")) != "2":
        return False, f"entry 3: items are {items!r}, not 2 Copper Wire"
    return True, ""


# ---------------------------------------------------------------------------
# The result file
# ---------------------------------------------------------------------------

def new_result() -> dict:
    """An empty check result, to fill with add_check."""
    return {"checks": []}


def add_check(result: dict, check_id: str, status: str,
              detail: str = "", value=None) -> dict:
    """Append one check: status is pass, fail or recorded."""
    entry: dict = {"id": check_id, "status": status, "detail": detail or ""}
    if value is not None:
        entry["value"] = value
    result.setdefault("checks", []).append(entry)
    return entry


def _collect_key_secrets() -> list[str]:
    """Every model key, token and password in this process's environment."""
    secrets_found: list[str] = []
    for name, value in os.environ.items():
        if not value or not isinstance(value, str):
            continue
        if name.endswith(("_API_KEY", "_TOKEN", "_PASSWORD")):
            secrets_found.append(value)
    return secrets_found


def _scrub_value(text: str, secrets_found: list[str]) -> str:
    out = text
    for secret in secrets_found:
        if secret and isinstance(secret, str) and secret in out:
            out = out.replace(secret, HIDDEN)
    return out


def _scrub_obj(obj, secrets_found: list[str]):
    if isinstance(obj, str):
        return _scrub_value(obj, secrets_found)
    if isinstance(obj, dict):
        return {key: _scrub_obj(value, secrets_found) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_scrub_obj(value, secrets_found) for value in obj]
    if isinstance(obj, tuple):
        return tuple(_scrub_obj(value, secrets_found) for value in obj)
    return obj


def _redact_result(result: dict, page_tokens, extra_secrets=()) -> dict:
    """A copy of the result with page tokens and keys replaced by [hidden].

    Page tokens go through the redaction function of
    the test tools. Model keys, the books token and the chat
    password never reach the file: every value of the environment whose
    name ends in ``_API_KEY``, ``_TOKEN`` or ``_PASSWORD``, plus every
    explicitly passed secret, is scrubbed the same way.
    """
    if isinstance(page_tokens, str):
        page_tokens = [page_tokens]
    if isinstance(extra_secrets, str):
        extra_secrets = [extra_secrets]
    tokens = [t for t in (page_tokens or []) if t]
    if C is not None and hasattr(C, "redact_obj"):  # pragma: no cover - the runner keeps its own redaction
        redacted = C.redact_obj(result, tokens)
    else:
        redacted = _scrub_obj(result, tokens)
    others = list(extra_secrets or []) + _collect_key_secrets()
    return _scrub_obj(redacted, others)


def write_results(out_dir, result: dict, page_tokens=(), extra_secrets=(), **kwargs) -> dict:
    """Write ``chatcheck.json`` into ``out_dir``. Returns the redacted result.

    Accepts the output folder as the first or the second argument: both
    ``(out_dir, result)`` and ``(result, out_dir)`` read the same way.
    """
    if isinstance(out_dir, dict) and isinstance(result, (str, os.PathLike)):
        out_dir, result = result, out_dir
    if page_tokens is None:
        page_tokens = ()
    if "page_token" in kwargs and not page_tokens:
        single = kwargs["page_token"]
        page_tokens = [single] if isinstance(single, str) else list(single or [])
    redacted = _redact_result(result, page_tokens, extra_secrets)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "chatcheck.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(redacted, handle, indent=2)
    return redacted


# Aliases: the file has one name, the writer function has several.
write_result = write_results
write_chatcheck = write_results
save_results = write_results
save_result = write_results


# ---------------------------------------------------------------------------
# Live-run helpers (processes, trial books, the page)
# ---------------------------------------------------------------------------

def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class OutputDrain(threading.Thread):
    """Reads a process's combined output so a full pipe never blocks it."""

    def __init__(self, proc):
        super().__init__(daemon=True)
        self.proc = proc
        self.lines: list[str] = []
        self._lock = threading.Lock()

    def run(self):
        try:
            for line in self.proc.stdout:
                with self._lock:
                    self.lines.append(line)
        except (ValueError, OSError):
            pass

    def text(self) -> str:
        with self._lock:
            return "".join(self.lines)


def stop_process(proc, timeout: float = 10) -> None:
    """Terminate a started program, then kill it when it stays up."""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
            proc.wait(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            pass


def http_json(method: str, url: str, *, body=None, timeout: float = 30):
    """One JSON call without auth (the books health check)."""
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    try:
        return status, json.loads(raw) if raw.strip() else None
    except ValueError:
        return status, raw


def wait_for_books_health(public_url: str, timeout: float = 60) -> bool:
    """True when GET /health answers {"ok": true} in time."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, data = http_json("GET", public_url + "/health", timeout=5)
        except (OSError, ValueError):
            time.sleep(0.5)
            continue
        if status == 200 and isinstance(data, dict) and data.get("ok") is True:
            return True
        time.sleep(0.5)
    return False


def start_books_server(env: dict, timeout: float = 60):
    """Start erpclaw-books-server. Returns (proc, drain, public_url)."""
    binary = shutil.which("erpclaw-books-server")
    if not binary:
        raise RuntimeError("erpclaw-books-server is not on PATH")
    last_error = "unknown"
    for _ in range(3):
        port = free_port()
        public_url = f"http://127.0.0.1:{port}"
        run_env = dict(env)
        run_env["ERPCLAW_BOOKS_LISTEN"] = f"127.0.0.1:{port}"
        run_env["ERPCLAW_BOOKS_PUBLIC_URL"] = public_url
        run_env["TZ"] = "UTC"
        run_env.setdefault("ERPCLAW_BOOKS_LOADER", "off")
        proc = subprocess.Popen(
            [binary], env=run_env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1)
        drain = OutputDrain(proc)
        drain.start()
        if wait_for_books_health(public_url, timeout=timeout):
            return proc, drain, public_url
        last_error = drain.text()[-2000:]
        stop_process(proc)
        time.sleep(1)
    raise RuntimeError(f"the books server did not start: {last_error}")


def token_from_link(link: str) -> str:
    """The page token: the last part of the link."""
    return link.rstrip("/").rsplit("/", 1)[-1]


def _normalize_forms(forms_data) -> list[dict]:
    """External link forms as [{"id", "url"}], in either shape."""
    if isinstance(forms_data, list) and all(
            isinstance(f, dict) and "url" in f for f in forms_data):
        return [{"id": f.get("id"), "url": f["url"]} for f in forms_data if f.get("url")]
    items = []
    if isinstance(forms_data, dict) and isinstance(forms_data.get("data"), list):
        items = forms_data["data"]
    elif isinstance(forms_data, list):
        items = forms_data
    out = []
    for form in items:
        if not isinstance(form, dict):
            continue
        for field in form.get("fields") or []:
            if isinstance(field, dict) and field.get("type") == "external" \
                    and field.get("url"):
                out.append({"id": form.get("id"), "url": field["url"]})
                break
    return out


def wait_for_form(chat, seen: set, timeout: float) -> dict | None:
    """The first new external form, or None when the limit passes."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            forms = _normalize_forms(chat.forms())
        except Exception:
            time.sleep(0.5)
            continue
        for form in forms:
            if form["id"] not in seen:
                return form
        time.sleep(0.5)
    return None


def _wait_idle(chat, sid: str, timeout: float) -> bool:
    """True when the turn ended in time (bool or TurnTimeout style)."""
    try:
        return bool(chat.wait_idle(sid, timeout))
    except Exception as exc:
        name = type(exc).__name__
        if name in ("TurnTimeout", "TimeoutError"):
            return False
        raise


def _open_session(chat, model: dict) -> str:
    """One chat session, in either shape."""
    if hasattr(chat, "session"):
        try:
            return chat.session("owner", model)
        except TypeError:
            return chat.session(model)
    if hasattr(chat, "create_session"):
        return chat.create_session(model)
    raise RuntimeError("the chat driver has neither session nor create_session")


def _read_card(page, token: str) -> dict:
    if hasattr(page, "get"):
        return page.get(token)
    if hasattr(page, "card"):
        return page.card(token)
    raise RuntimeError("the page client has neither get nor card")


def _door_receivables(engine) -> str | None:
    from erpclaw_core import door as door_mod

    answer = door_mod.act(engine, "get_metric", {"metric": "receivables"},
                          door_mod.person(engine, "owner"))
    if isinstance(answer, dict):
        return (answer.get("data") or {}).get("value")
    return None


def _approval_secrets(engine) -> tuple[list, list]:
    from sqlalchemy import select

    from erpclaw_core import models as models_mod

    with engine.connect() as conn:
        rows = conn.execute(select(models_mod.approval.c.id,
                                   models_mod.approval.c.digest)).all()
    return [row[0] for row in rows], [row[1] for row in rows]


def _server_env(database_url: str) -> dict:
    """The books server's environment: today's settings, without any
    loader an earlier play left behind."""
    env = dict(os.environ)
    env["ERPCLAW_DATABASE_URL"] = database_url
    env["ERPCLAW_BOOKS_OPEN_PAGE"] = "1"
    env["ERPCLAW_TODAY"] = TEST_DATE
    env.pop("ERPCLAW_BOOKS_TOOLS", None)
    env.pop("ERPCLAW_BOOKS_TOKEN", None)
    for name in ("ERPCLAW_BOOKS_LOADER", "ERPCLAW_BOOKS_START_AREAS",
                 "ERPCLAW_BOOKS_KEPT_FILE"):
        env.pop(name, None)
    # The loader-on live set, the loader-on tool-server play and live acceptance run prove the on path.
    env["ERPCLAW_BOOKS_LOADER"] = "off"
    return env


def _expected_books_tools(engine) -> list[str]:
    """The live tool list: every offered action the books server does not
    hold (its hold list, read as the server reads it) plus the status tool."""
    from erpclaw_books_server import held
    from erpclaw_core import door as door_mod

    person = door_mod.person(engine, "owner")
    entries = door_mod.tools(engine, person)
    held_now = held.held_tools()
    names = ["books_" + entry["function"]["name"] for entry in entries
             if entry["function"]["name"] not in held_now]
    names.append("books_get_approval_status")
    return sorted(names)


def _issue_owner_token(books_obj, trial) -> str:
    from erpclaw_core import administration

    owner_engine = books_obj.open(trial.name, runtime=False)
    try:
        with owner_engine.begin() as conn:
            return administration.issue_token(conn, "owner")
    finally:
        try:
            owner_engine.dispose()
        finally:
            if owner_engine in books_obj.engines:
                books_obj.engines.remove(owner_engine)


def _start_chat(chatdrive_mod, *, chat_path: str, books_url: str,
                books_token: str, trial_dir: str, rendered_settings: dict):
    """One chat program on the stand-in model, with no model key."""
    chat = chatdrive_mod.Chat(
        chat_path=chat_path, books_url=books_url, books_token=books_token,
        books_today=TEST_DATE, trial_dir=trial_dir,
        settings=rendered_settings, keep_keys=())
    chat.start()
    return chat
