"""Drive the chat program for one trial.

One server per trial, one session per person. Starts ``<chat> serve``,
opens sessions, sends sentences, waits for turns to end, reads tool
calls and replies, lists waiting links, and stops runaways. It is the
replacement of ``ChatProcess`` (the old driver).

This module never answers a card and never sends "always" anywhere.
It only drives the chat program and reads what happened. It never
reads, prints or stores a model key or the books token. Keys pass
through the environment untouched.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

_ENGINE_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(_ENGINE_ROOT))

from chatside import settings as chat_settings  # noqa: E402  (read only)


class ChatError(Exception):
    """The harness failed: the program did not start, HTTP failed, bad JSON."""

    def __init__(self, message, *, sid=None, step=None):
        super().__init__(message)
        self.sid = sid
        self.session_id = sid
        self.step = step


class TurnTimeout(Exception):
    """No idle in time. The driver sends interrupt before raising."""

    def __init__(self, message, *, sid=None, step=None):
        super().__init__(message)
        self.sid = sid
        self.session_id = sid
        self.step = step


def _basic(password: str) -> str:
    return "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def _stop_process(proc, timeout: float = 10) -> None:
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


class _OutputDrain(threading.Thread):
    """Reads combined output so a full pipe never blocks the program."""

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


def tool_parts(messages) -> list[dict]:
    """Only the completed ``books_*`` parts, in order."""
    out: list[dict] = []
    for part in messages or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") != "tool":
            continue
        name = part.get("name")
        if not isinstance(name, str) or not name.startswith("books_"):
            continue
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        if state.get("status") != "completed":
            continue
        out.append(part)
    return out


def form_token(url: str) -> str:
    """The page token: the last part of the URL."""
    if not isinstance(url, str):
        return ""
    return url.rstrip("/").rsplit("/", 1)[-1]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def tokens_of(raw) -> tuple:
    """The model's tokens over raw session messages: ``(input, output)``.

    Sums the ``tokens`` of every assistant message (``input`` and
    ``output`` counted apart). Each side is ``None`` when no message
    reports it, or when any assistant message lacks it: a value that
    is not known is ``None``, never a guess, so a partial sum is
    never shown as the total.
    """
    total_in: float | int = 0
    total_out: float | int = 0
    seen_any = False
    seen_in = seen_out = False
    missing_in = missing_out = False
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        if message.get("type") != "assistant":
            continue
        seen_any = True
        tokens = message.get("tokens")
        if not isinstance(tokens, dict):
            missing_in = missing_out = True
            continue
        value_in = tokens.get("input")
        if _is_number(value_in):
            total_in += value_in
            seen_in = True
        else:
            missing_in = True
        value_out = tokens.get("output")
        if _is_number(value_out):
            total_out += value_out
            seen_out = True
        else:
            missing_out = True
    if not seen_any:
        return (None, None)
    result_in = total_in if seen_in and not missing_in else None
    result_out = total_out if seen_out and not missing_out else None
    return (result_in, result_out)


def calls_of(raw) -> int | None:
    """The number of assistant messages (model answers) in raw messages.

    Counts every assistant message. ``None`` when there is none: a
    value that is not known is ``None``, never a guess.
    """
    count = 0
    seen_any = False
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        if message.get("type") != "assistant":
            continue
        seen_any = True
        count += 1
    if not seen_any:
        return None
    return count


def cache_of(raw) -> tuple:
    """The cached tokens over raw session messages: ``(read, write)``.

    Sums ``tokens.cache.read`` and ``tokens.cache.write`` of every
    assistant message, counted apart. Each side is ``None`` when no
    message reports it, or when any assistant message lacks it: a value
    that is not known is ``None``, never a guess, so a partial sum is
    never shown as the total.
    """
    total_read: float | int = 0
    total_write: float | int = 0
    seen_any = False
    seen_read = seen_write = False
    missing_read = missing_write = False
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        if message.get("type") != "assistant":
            continue
        seen_any = True
        tokens = message.get("tokens")
        cache = tokens.get("cache") if isinstance(tokens, dict) else None
        if not isinstance(cache, dict):
            missing_read = missing_write = True
            continue
        value_read = cache.get("read")
        if _is_number(value_read):
            total_read += value_read
            seen_read = True
        else:
            missing_read = True
        value_write = cache.get("write")
        if _is_number(value_write):
            total_write += value_write
            seen_write = True
        else:
            missing_write = True
    if not seen_any:
        return (None, None)
    result_read = total_read if seen_read and not missing_read else None
    result_write = total_write if seen_write and not missing_write else None
    return (result_read, result_write)


def cost_of(raw) -> str | None:
    """The recorded cost over raw session messages, as decimal text.

    Sums the ``cost`` (US dollars) of every assistant message. Each
    value goes through ``Decimal(str(value))``, so no float rounding
    leaks into the sum, and the result is written with
    ``format(total, "f")``. ``None`` when there is no assistant
    message, or when any assistant message lacks a cost: a value that
    is not known is ``None``, never a guess, so a partial sum is never
    shown as the total.
    """
    total = Decimal(0)
    seen_any = False
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        if message.get("type") != "assistant":
            continue
        seen_any = True
        value = message.get("cost")
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            try:
                total += Decimal(str(value))
            except (InvalidOperation, ValueError):
                return None
        elif isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                total += Decimal(text)
            except (InvalidOperation, ValueError):
                return None
        else:
            return None
        if not total.is_finite():
            return None
    if not seen_any:
        return None
    if not total.is_finite():
        return None
    return format(total, "f")


def server_seconds_of(raw) -> float | None:
    """The books tool time over raw session messages, in seconds.

    Sums, over every completed ``books_*`` tool part, ``completed``
    minus ``ran`` (else ``created``), in milliseconds divided by a
    thousand. ``None`` when no books tool call reports a duration, or
    when any completed books call lacks one: a value that is not
    known is ``None``, never a guess, so a partial sum is never shown
    as the total. A call that never completed has no duration yet and
    is not a missing value.
    """
    total = 0.0
    seen = False
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        if message.get("type") != "assistant":
            continue
        content = message.get("content")
        if content is None:
            content = message.get("parts")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") != "tool":
                continue
            name = part.get("name")
            if not isinstance(name, str) or not name.startswith("books_"):
                continue
            state = part.get("state") \
                if isinstance(part.get("state"), dict) else {}
            status = state.get("status")
            if status is not None and status != "completed":
                continue
            when = part.get("time")
            if not isinstance(when, dict):
                return None
            end = when.get("completed")
            if not _is_number(end):
                return None
            start = when.get("ran")
            if not _is_number(start):
                start = when.get("created")
            if not _is_number(start):
                return None
            if end < start:
                return None
            total += (end - start) / 1000.0
            seen = True
    if not seen:
        return None
    return round(total, 3)


def provider_of(raw) -> str | None:
    """The provider that served the step's model answer, or ``None``.

    Reads the ``provider`` name the chat program kept on the step's
    assistant messages (their ``native`` record): the serving endpoint
    OpenRouter names with each answer. ``None`` when no assistant
    message reports one, when any assistant message lacks one, or
    when two report different ones: a value that is not known is
    ``None``, never a guess, so a mixed step is never shown as one
    provider's.
    """
    found: str | None = None
    seen_any = False
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        if message.get("type") != "assistant":
            continue
        seen_any = True
        native = message.get("native")
        name = native.get("provider") if isinstance(native, dict) else None
        if not isinstance(name, str) or not name:
            return None
        if found is None:
            found = name
        elif found != name:
            return None
    if not seen_any:
        return None
    return found


def first_token_seconds_of(raw) -> float | None:
    """The step's time to the first token, in seconds, or ``None``.

    From the step's user message (``time.created``) to the first
    token of the step's model answer (``time.firstToken`` of its
    assistant messages), in milliseconds divided by a thousand. The
    chat program sets ``firstToken`` when the provider streams the
    first output, text, reasoning or tool call. ``None`` when the
    step holds no user message, when no assistant message reports a
    first token, or when the first token predates the step's words:
    a value that is not known is ``None``, never a guess.
    """
    asked: float | int | None = None
    first: float | int | None = None
    for message in raw or []:
        if not isinstance(message, dict):
            continue
        when = message.get("time")
        if not isinstance(when, dict):
            continue
        if message.get("type") == "user":
            made = when.get("created")
            if _is_number(made) and (asked is None or made < asked):
                asked = made
        elif message.get("type") == "assistant":
            token = when.get("firstToken")
            if _is_number(token) and (first is None or token < first):
                first = token
    if asked is None or first is None:
        return None
    if first < asked:
        return None
    return round((first - asked) / 1000.0, 3)


def _is_idle_event(event, sid: str) -> bool:
    try:
        if not isinstance(event, dict):
            return False
        etype = event.get("type")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        sess = data.get("sessionID") or event.get("sessionID") or ""
        if etype == "session.status":
            if sess != sid:
                return False
            status = data.get("status") if "status" in data else event.get("status")
            if isinstance(status, dict):
                return status.get("type") == "idle"
            if isinstance(status, str):
                return status == "idle"
            return False
        if etype == "session.idle":
            return sess == sid
        if etype in ("session.execution.succeeded",
                     "session.execution.interrupted",
                     "session.execution.failed"):
            return sess == sid
        return False
    except Exception:
        return False


class Chat:
    """The chat program over HTTP, with Basic auth and the work folder."""

    def __init__(self, *, chat_path: str, books_url: str, books_token: str,
                 books_today: str, trial_dir: str, settings: dict,
                 keep_keys: tuple[str, ...] = ()):
        self.chat_path = chat_path
        self.books_url = books_url
        self._books_token = books_token
        self.books_today = books_today
        self.trial_dir = trial_dir
        self._settings = settings
        self.keep_keys = tuple(keep_keys)
        self.step = None
        self._proc = None
        self._drain: _OutputDrain | None = None
        self._base_url: str | None = None
        self._work_dir: str | None = None
        self._password: str | None = None
        self._sessions: dict[str, str] = {}

    # -- start and stop -----------------------------------------------

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            raise ChatError("chat is already started", sid=None, step=self.step)
        try:
            env_base = chat_settings.trial_env(
                self.trial_dir, keep_keys=self.keep_keys)
        except Exception as exc:
            raise ChatError(f"trial_env failed: {exc}", sid=None,
                            step=self.step) from exc
        work_dir = os.path.join(self.trial_dir, "work")
        self._work_dir = work_dir
        try:
            os.makedirs(work_dir, exist_ok=True)
            with open(os.path.join(work_dir, "opencode.json"), "w",
                      encoding="utf-8") as handle:
                json.dump(self._settings, handle, indent=2)
        except OSError as exc:
            raise ChatError(f"could not write opencode.json: {exc}", sid=None,
                            step=self.step) from exc
        chat_pass = secrets.token_urlsafe(16)
        self._password = chat_pass
        env = dict(env_base)
        env["OPENCODE_PASSWORD"] = chat_pass
        env["ERPCLAW_BOOKS_TOKEN"] = self._books_token
        env["ERPCLAW_TODAY"] = self.books_today
        env["TZ"] = "UTC"
        last_error = "unknown"
        for _ in range(3):
            try:
                port = _free_port()
            except OSError as exc:
                last_error = f"no free port: {exc}"
                continue
            try:
                proc = subprocess.Popen(
                    [self.chat_path, "serve", "--hostname", "127.0.0.1",
                     "--port", str(port)],
                    env=env, cwd=work_dir, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            except (OSError, ValueError) as exc:
                last_error = f"chat did not start: {exc}"
                time.sleep(1)
                continue
            drain = _OutputDrain(proc)
            drain.start()
            base_url = None
            deadline = time.time() + 60
            while time.time() < deadline and proc.poll() is None:
                for line in drain.text().splitlines():
                    match = re.search(r"server listening on (\S+)", line)
                    if match:
                        base_url = match.group(1).rstrip("/")
                        break
                if base_url:
                    break
                time.sleep(0.2)
            if base_url:
                self._proc = proc
                self._drain = drain
                self._base_url = base_url
                return
            try:
                last_error = drain.text()[-2000:] or f"exit {proc.poll()}"
            except Exception:
                last_error = f"exit {proc.poll()}"
            _stop_process(proc)
            try:
                drain.join(timeout=2)
            except Exception:
                pass
            time.sleep(1)
        raise ChatError(f"the chat program did not start: {last_error}",
                        sid=None, step=self.step)

    def stop(self) -> None:
        proc = self._proc
        drain = self._drain
        self._proc = None
        self._drain = None
        if proc is None:
            return
        _stop_process(proc, timeout=10)
        if drain is not None:
            try:
                drain.join(timeout=5)
            except Exception:
                pass

    # -- HTTP ----------------------------------------------------------

    def _url(self, path: str) -> str:
        if self._base_url is None or self._work_dir is None:
            raise ChatError("chat is not started", sid=None, step=self.step)
        if path == "/api/form" or "/session/" in path:
            query = urllib.parse.urlencode(
                {"location[directory]": self._work_dir})
            sep = "&" if "?" in path else "?"
            return f"{self._base_url}{path}{sep}{query}"
        return f"{self._base_url}{path}"

    def _request(self, method: str, path: str, *, body=None, timeout: float = 30,
                 sid=None):
        if self._base_url is None or self._password is None:
            raise ChatError("chat is not started", sid=sid, step=self.step)
        url = self._url(path)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        headers["Authorization"] = _basic(self._password)
        request = urllib.request.Request(url, data=data, headers=headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
                status = response.status
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            raise ChatError(f"{method} {path} failed: {exc.code} {raw[:300]}",
                            sid=sid, step=self.step) from exc
        except (OSError, ValueError) as exc:
            raise ChatError(f"{method} {path} failed: {exc}", sid=sid,
                            step=self.step) from exc
        if not raw.strip():
            return status, None
        try:
            return status, json.loads(raw)
        except ValueError as exc:
            raise ChatError(f"{method} {path} gave bad JSON: {raw[:300]}",
                            sid=sid, step=self.step) from exc

    # -- sessions and turns --------------------------------------------

    def session(self, person: str, model: dict) -> str:
        if person in self._sessions:
            return self._sessions[person]
        status, data = self._request(
            "POST", "/api/session",
            body={"agent": "erpclaw", "model": model,
                  "location": {"directory": self._work_dir}},
            timeout=60, sid=None)
        if status != 200 or not isinstance(data, dict):
            raise ChatError(f"POST /api/session failed: {status}", sid=None,
                            step=self.step)
        inner = data.get("data")
        sid = (inner or {}).get("id") if isinstance(inner, dict) else None
        if not sid:
            sid = data.get("id")
        if not sid:
            raise ChatError("POST /api/session gave no id", sid=None,
                            step=self.step)
        self._sessions[person] = sid
        return sid

    def prompt(self, sid: str, text: str, files=None) -> None:
        body: dict = {"text": text}
        if files is not None:
            body["files"] = list(files)
        status, _ = self._request(
            "POST", f"/api/session/{sid}/prompt", body=body,
            timeout=60, sid=sid)
        if status not in (200, 201, 202, 204):
            raise ChatError(f"POST .../prompt failed: {status}", sid=sid,
                            step=self.step)

    def _get_raw_data(self, sid: str, timeout: float = 30) -> list:
        # Every message oldest first, every page. The route
        # answers newest first in pages of 50 by default; ask for the
        # oldest-first order and follow cursor.next until the last.
        out: list = []
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            if cursor is None:
                path = f"/api/session/{sid}/message?order=asc"
            else:
                enc = urllib.parse.quote(cursor, safe="")
                path = f"/api/session/{sid}/message?cursor={enc}"
            status, data = self._request(
                "GET", path, timeout=timeout, sid=sid)
            if status != 200:
                raise ChatError(f"GET .../message failed: {status}", sid=sid,
                                step=self.step)
            if isinstance(data, list):
                out.extend(data)
                break
            if not isinstance(data, dict) \
                    or not isinstance(data.get("data"), list):
                raise ChatError("GET .../message gave bad shape", sid=sid,
                                step=self.step)
            page = data["data"]
            out.extend(page)
            cursor_obj = data.get("cursor")
            nxt = cursor_obj.get("next") \
                if isinstance(cursor_obj, dict) else None
            if not isinstance(nxt, str) or not nxt:
                break
            if not page:
                break
            if nxt in seen:
                break
            seen.add(nxt)
            if len(seen) > 10000:
                break
            cursor = nxt
        return out

    @staticmethod
    def _count_idle(raw: list) -> int:
        total = 0
        for message in raw:
            if isinstance(message, dict) and message.get("type") == "idle":
                total += 1
        return total

    @staticmethod
    def _has_running_or_streaming(raw: list) -> bool:
        for message in raw:
            if not isinstance(message, dict):
                continue
            if message.get("type") != "assistant":
                continue
            content = message.get("content")
            if content is None:
                content = message.get("parts")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") != "tool":
                    continue
                state = part.get("state") \
                    if isinstance(part.get("state"), dict) else {}
                if state.get("status") in ("running", "streaming"):
                    return True
        return False

    def messages(self, sid: str) -> list[dict]:
        raw = self._get_raw_data(sid, timeout=30)

        def _created(message) -> float:
            try:
                if not isinstance(message, dict):
                    return 0
                when = message.get("time") or {}
                made = when.get("created", 0) if isinstance(when, dict) else 0
                if isinstance(made, (int, float)):
                    return float(made)
                return 0
            except Exception:
                return 0

        out: list[dict] = []
        for message in sorted(raw, key=_created):
            if not isinstance(message, dict):
                continue
            if message.get("type") != "assistant":
                continue
            content = message.get("content")
            if content is None:
                content = message.get("parts")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                kind = part.get("type")
                if kind == "text":
                    text = part.get("text")
                    if isinstance(text, str):
                        out.append({"type": "text", "text": text})
                elif kind == "tool":
                    state = part.get("state") \
                        if isinstance(part.get("state"), dict) else {}
                    status = state.get("status")
                    kept: dict = {}
                    if status is not None:
                        kept["status"] = status
                    if status == "completed" and "content" in state:
                        kept["content"] = state["content"]
                    out.append({"type": "tool", "name": part.get("name"),
                                "input": state.get("input"), "state": kept})
        return out

    def raw_messages(self, sid: str) -> list:
        """Every session message as the chat program sent it, oldest first.

        The runner reads the model's tokens and the books tool times
        of a turn from this (``tokens_of``, ``server_seconds_of``);
        ``messages`` keeps its parsed shape.
        """
        return list(self._get_raw_data(sid, timeout=30))

    def forms(self) -> list[dict]:
        status, data = self._request("GET", "/api/form", timeout=15, sid=None)
        if status != 200:
            raise ChatError(f"GET /api/form failed: {status}", sid=None,
                            step=self.step)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            items = data["data"]
        elif isinstance(data, list):
            items = data
        else:
            raise ChatError("GET /api/form gave bad shape", sid=None,
                            step=self.step)
        out: list[dict] = []
        for form in items:
            if not isinstance(form, dict):
                continue
            if form.get("sessionID") != "global":
                continue
            fields = form.get("fields") or []
            if not isinstance(fields, list):
                continue
            for field in fields:
                if isinstance(field, dict) \
                        and field.get("type") == "external" \
                        and field.get("url"):
                    out.append({"id": form.get("id"), "url": field["url"]})
                    break
        return out

    def interrupt(self, sid: str) -> None:
        status, _ = self._request(
            "POST", f"/api/session/{sid}/interrupt", body={}, timeout=15,
            sid=sid)
        if status not in (200, 201, 202, 204):
            raise ChatError(f"POST .../interrupt failed: {status}", sid=sid,
                            step=self.step)

    def close_global_form(self, form_id: str) -> None:
        status, _ = self._request(
            "POST", f"/api/session/global/form/{form_id}/reply",
            body={"answer": {"elicitation": True}}, timeout=30, sid=None)
        if status not in (200, 201, 202, 204):
            raise ChatError(f"POST .../reply failed: {status}", sid=None,
                            step=self.step)

    # -- wait -----------------------------------------------------------

    def _poll_wait(self, sid: str, timeout: float) -> bool:
        url = self._url(f"/api/experimental/session/{sid}/wait")
        data = json.dumps({}).encode()
        headers = {"Accept": "application/json",
                   "Content-Type": "application/json",
                   "Authorization": _basic(self._password or "")}
        request = urllib.request.Request(url, data=data, headers=headers,
                                         method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return 200 <= response.status < 300
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                raw = ""
            raise ChatError(f"POST .../wait failed: {exc.code} {raw}", sid=sid,
                            step=self.step) from exc
        except (TimeoutError, socket.timeout):
            return False
        except OSError as exc:
            if isinstance(exc, urllib.error.URLError) and isinstance(
                    exc.reason, (TimeoutError, socket.timeout)):
                return False
            raise ChatError(f"POST .../wait failed: {exc}", sid=sid,
                            step=self.step) from exc

    def _watch_events(self, sid: str, idle_found: threading.Event,
                      stop_event: threading.Event, deadline: float,
                      holder: dict) -> None:
        try:
            if self._base_url is None or self._password is None:
                return
            url = f"{self._base_url}/api/event"
            headers = {"Accept": "text/event-stream",
                       "Authorization": _basic(self._password)}
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                response = urllib.request.urlopen(request, timeout=5)
            except (OSError, ValueError):
                return
            holder["resp"] = response
            try:
                data_lines: list[str] = []
                while not stop_event.is_set() and not idle_found.is_set() \
                        and time.monotonic() < deadline:
                    try:
                        line = response.readline()
                    except (OSError, TimeoutError):
                        continue
                    except Exception:
                        break
                    if not line:
                        break
                    try:
                        text = line.decode("utf-8", "replace")
                    except Exception:
                        continue
                    if text.strip() == "":
                        if data_lines:
                            payload = "\n".join(data_lines)
                            data_lines = []
                            try:
                                event = json.loads(payload)
                            except ValueError:
                                continue
                            if _is_idle_event(event, sid):
                                idle_found.set()
                                break
                        continue
                    if text.startswith("data:"):
                        content = text[5:]
                        if content.startswith(" "):
                            content = content[1:]
                        data_lines.append(content.rstrip("\r\n"))
            finally:
                try:
                    response.close()
                except Exception:
                    pass
        except Exception:
            pass

    def wait_idle(self, sid: str, timeout: float) -> bool:
        if self._proc is None or self._base_url is None \
                or self._password is None:
            raise ChatError("chat is not started", sid=sid, step=self.step)
        try:
            limit = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ChatError(f"bad timeout {timeout!r}", sid=sid,
                            step=self.step) from exc
        deadline = time.monotonic() + limit
        first = min(10.0, limit) if limit > 0 else 1.0
        baseline = self._count_idle(
            self._get_raw_data(sid, timeout=max(0.5, first)))
        idle_found = threading.Event()
        stop_event = threading.Event()
        holder: dict = {}
        watcher = threading.Thread(
            target=self._watch_events,
            args=(sid, idle_found, stop_event, deadline, holder), daemon=True)
        watcher.start()
        last_poll = 0.0
        try:
            while True:
                now = time.monotonic()
                remaining = deadline - now
                if idle_found.is_set():
                    return True
                if remaining <= 0:
                    break
                if now - last_poll >= 2.0:
                    last_poll = now
                    wait_timeout = min(2.0, remaining)
                    if wait_timeout < 0.1:
                        wait_timeout = 0.1
                    if self._poll_wait(sid, timeout=wait_timeout):
                        return True
                    remaining2 = deadline - time.monotonic()
                    if remaining2 <= 0:
                        break
                    if idle_found.is_set():
                        return True
                    raw = self._get_raw_data(
                        sid, timeout=min(10.0, remaining2))
                    if self._has_running_or_streaming(raw):
                        pass
                    elif self._count_idle(raw) > baseline:
                        return True
                remaining3 = deadline - time.monotonic()
                if remaining3 <= 0:
                    break
                if idle_found.is_set():
                    return True
                time.sleep(min(0.1, remaining3))
            try:
                self.interrupt(sid)
            except Exception:
                pass
            raise TurnTimeout(f"no idle in time for session {sid}", sid=sid,
                              step=self.step)
        finally:
            stop_event.set()
            response = holder.get("resp")
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            watcher.join(timeout=1.0)
