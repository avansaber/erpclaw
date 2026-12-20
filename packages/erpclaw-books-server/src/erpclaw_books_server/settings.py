"""The environment settings of the books server.

Every setting comes from the environment.
``load`` reads and parses them, and the ``check_*`` functions refuse to
start with a reason that names the problem. Nothing here prints a token.

In the open mode the start also mints the open-mode token of the start and
writes it to a 0600 file in the state folder, one file per listen port, so
that two servers on one machine never share a token. The runner reads the
same file. The token itself is never logged; only the start line prints it.
"""
from __future__ import annotations

import ipaddress
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from erpclaw_core import credentials


class StartupRefused(Exception):
    """The server refuses to start. The message names the reason in one line."""


DEFAULT_LISTEN = "127.0.0.1:8001"
DEFAULT_PUBLIC_URL = "http://127.0.0.1:8001"


@dataclass(frozen=True)
class Settings:
    """The parsed settings. ``tools`` is None when every action is offered.

    ``open_token`` is the open-mode token of the start. Only a real start
    mints one; a server built without it answers as before, with no token
    check, so tests that build an open server without a token still run.

    ``due_hour`` is the company-local hour of the daily due-work run:
    the waiting page shows the due-work line from this hour on,
    and the timer sends the chat line at it.

    ``loader``, ``start_areas`` and ``kept_file`` are the loader's:
    off, no start areas and no file keep the list of before the loader.

    ``schema`` is the shape of the offered tool schemas: "slim"
    drops ``"default": null`` and the limit keys the door checks anyway;
    "full" serves today's schemas (the rollback).
    """

    listen: str
    host: str
    port: int
    public_url: str
    tools: tuple[str, ...] | None
    link_request: str  # "auto" | "off"
    open_page: bool
    open_token: str | None = None
    due_hour: int = 8
    loader: bool = False
    start_areas: tuple[str, ...] = ()
    kept_file: Path | None = None
    schema: str = "slim"  # "slim" | "full"


OPEN_TOKEN_COOKIE = "erpclaw_open"
OPEN_TOKEN_QUERY = "token"
OPEN_TOKEN_FILE_PREFIX = "open-token-"


def one_line(text: object) -> str:
    """A message fit to print on one line: never an address with a password."""
    shown = " ".join(str(text).split())
    shown = re.sub(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/?#@'\"]*:)[^\s@'\"]+@", r"\1***@", shown)
    shown = re.sub(r"(password=)[^\s&'\"]+", r"\1***", shown, flags=re.IGNORECASE)
    return shown or "The server cannot start."


def parse_listen(raw: str) -> tuple[str, int]:
    """A ``host:port`` value as ``(host, port)``; brackets around IPv6 are allowed."""
    value = (raw or "").strip()
    host, sep, port_text = (value[1:].partition("]:") if value.startswith("[")
                            else value.rpartition(":"))
    if value.startswith("["):
        if not sep or not host or not port_text:
            raise StartupRefused(
                f"ERPCLAW_BOOKS_LISTEN is {raw!r}, which is not host:port "
                f"(for example {DEFAULT_LISTEN}).")
        host = host
    elif not sep or not host or not port_text:
        raise StartupRefused(
            f"ERPCLAW_BOOKS_LISTEN is {raw!r}, which is not host:port "
            f"(for example {DEFAULT_LISTEN}).")
    try:
        port = int(port_text, 10)
    except ValueError:
        raise StartupRefused(
            f"ERPCLAW_BOOKS_LISTEN is {raw!r}, whose port is not a number.") from None
    if not 1 <= port <= 65535:
        raise StartupRefused(
            f"ERPCLAW_BOOKS_LISTEN is {raw!r}, whose port is not 1 to 65535.")
    return host, port


def parse_tools(raw: str | None) -> tuple[str, ...] | None:
    """Action names with commas between them. Empty means all (None)."""
    if raw is None:
        return None
    names = tuple(part for part in (p.strip() for p in raw.split(",")) if part)
    return names or None


def parse_loader(raw: str | None) -> bool:
    """``ERPCLAW_BOOKS_LOADER``: on or off; not set or empty means on."""
    value = (raw or "").strip()
    if value in ("", "on"):
        return True
    if value == "off":
        return False
    raise StartupRefused(f"ERPCLAW_BOOKS_LOADER is {raw!r}, which is neither on nor off.")


def parse_areas(raw: str | None) -> tuple[str, ...]:
    """Area names with commas between them. Empty means none."""
    return parse_tools(raw) or ()


def parse_kept_file(raw: str | None) -> Path | None:
    """The path of the kept file; not set or empty means no file."""
    value = (raw or "").strip()
    return Path(value) if value else None


def parse_schema(raw: str | None) -> str:
    """``ERPCLAW_BOOKS_SCHEMA``: full or slim; not set or empty means slim."""
    value = (raw or "").strip()
    if value in ("", "slim"):
        return "slim"
    if value == "full":
        return "full"
    raise StartupRefused(f"ERPCLAW_BOOKS_SCHEMA is {raw!r}, which is neither full nor slim.")


def load() -> Settings:
    """Read the settings from the environment."""
    listen_raw = os.environ.get("ERPCLAW_BOOKS_LISTEN", DEFAULT_LISTEN)
    host, port = parse_listen(listen_raw)
    public_url = os.environ.get("ERPCLAW_BOOKS_PUBLIC_URL", DEFAULT_PUBLIC_URL).strip().rstrip("/")
    if not public_url:
        raise StartupRefused("ERPCLAW_BOOKS_PUBLIC_URL is empty, so the server cannot make links.")
    link_request = os.environ.get("ERPCLAW_BOOKS_LINK_REQUEST", "auto").strip()
    if link_request not in ("auto", "off"):
        raise StartupRefused(
            f"ERPCLAW_BOOKS_LINK_REQUEST is {link_request!r}, which is neither auto nor off.")
    return Settings(listen=f"{host}:{port}", host=host, port=port, public_url=public_url,
                    tools=parse_tools(os.environ.get("ERPCLAW_BOOKS_TOOLS")),
                    link_request=link_request,
                    open_page=os.environ.get("ERPCLAW_BOOKS_OPEN_PAGE") == "1",
                    due_hour=parse_due_hour(os.environ.get("ERPCLAW_BOOKS_DUE_HOUR")),
                    loader=parse_loader(os.environ.get("ERPCLAW_BOOKS_LOADER")),
                    start_areas=parse_areas(os.environ.get("ERPCLAW_BOOKS_START_AREAS")),
                    kept_file=parse_kept_file(os.environ.get("ERPCLAW_BOOKS_KEPT_FILE")),
                    schema=parse_schema(os.environ.get("ERPCLAW_BOOKS_SCHEMA")))


def parse_due_hour(raw: str | None) -> int:
    """The daily due-work hour: a whole hour of the company day, 0 to 23."""
    if raw is None or not raw.strip():
        return 8
    try:
        hour = int(raw.strip(), 10)
    except ValueError:
        raise StartupRefused(
            f"ERPCLAW_BOOKS_DUE_HOUR is {raw!r}, whose hour is not a number.") from None
    if not 0 <= hour <= 23:
        raise StartupRefused(
            f"ERPCLAW_BOOKS_DUE_HOUR is {raw!r}, whose hour is not 0 to 23.")
    return hour


def is_loopback(host: str) -> bool:
    """Whether the listen host is the loopback interface or the name localhost."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_tool_names(tools: tuple[str, ...] | None, known: object) -> None:
    """Refuse to start when a listed name is not an action, and name it."""
    if not tools:
        return
    for name in tools:
        if name not in known:  # type: ignore[operator]
            raise StartupRefused(
                f"ERPCLAW_BOOKS_TOOLS names {name}, which is not an action. "
                "Only action names with commas between them are allowed.")


def check_area_names(areas: tuple[str, ...], known: list[str]) -> None:
    """Refuse to start when a start area is not a tool area, and name it."""
    for name in areas:
        if name not in known:
            raise StartupRefused(
                f"ERPCLAW_BOOKS_START_AREAS names {name}, which is not a tool area. "
                f"The areas are {', '.join(known)}.")


def check_open_mode(settings: Settings, marked: bool) -> None:
    """Refuse to start when the open page is set without its conditions: the
    listen address and the public address are both loopback, and the books
    carry the test or demo mark. A public address that is not loopback means
    the page is reached from outside (a tunnel or a proxy), so it refuses."""
    if not settings.open_page:
        return
    if not is_loopback(settings.host):
        raise StartupRefused(
            "ERPCLAW_BOOKS_OPEN_PAGE is set, but ERPCLAW_BOOKS_LISTEN names "
            f"{settings.host}, which is not a loopback address. The open page "
            "is allowed on a loopback address only.")
    try:
        public_host = urlsplit(settings.public_url).hostname
    except ValueError:  # an address that cannot be read, such as an open bracket
        public_host = None
    if not public_host or not is_loopback(public_host):
        shown = public_host or "no host"
        raise StartupRefused(
            "ERPCLAW_BOOKS_OPEN_PAGE is set, but ERPCLAW_BOOKS_PUBLIC_URL names "
            f"{shown}, which is not a loopback address. The open page "
            "is allowed on a loopback address only.")
    if not marked:
        raise StartupRefused(
            "ERPCLAW_BOOKS_OPEN_PAGE is set, but these books carry no test or "
            "demo mark. The open page is allowed on marked books only.")


def state_dir() -> Path:
    """The state folder: ``ERPCLAW_BOOKS_STATE_DIR``, else the engine's home
    (``ERPCLAW_HOME``), else ``./var`` under the current folder."""
    raw = os.environ.get("ERPCLAW_BOOKS_STATE_DIR")
    if raw:
        return Path(raw)
    home = os.environ.get("ERPCLAW_HOME")
    return Path(home) if home else Path.cwd() / "var"


def open_token_file(port: int) -> Path:
    """The token file of one start: ``open-token-<port>`` in the state
    folder. One file per listen port, so two servers on one machine never
    share a token file."""
    return state_dir() / f"{OPEN_TOKEN_FILE_PREFIX}{int(port)}"


def mint_open_token() -> str:
    """A fresh open-mode token: 43 URL-safe characters of randomness."""
    return credentials.fresh_token(lambda: secrets.token_urlsafe(32))


def write_open_token(path: Path, token: str) -> None:
    """Write the token to its file, readable by this user only (0600).

    The folder is made when missing. The token goes to a new owner-only temp
    file beside the path, which is then renamed over it: a file or link
    already at the path is replaced itself, never written through, and the
    token is never in a wider-moded file.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(f"{token}\n".encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def read_open_token(path: Path) -> str | None:
    """The token in its file, or None when the file is missing, unreadable
    or empty. A file that is not there means a server without a token."""
    try:
        with open(path, encoding="ascii") as handle:
            text = handle.read().strip()
    except (OSError, ValueError, UnicodeError):
        return None
    return text or None


def open_token_for_url(public_url: str) -> str | None:
    """The open-mode token of the server at ``public_url``, from its token
    file in the state folder, or None when there is none."""
    try:
        port = urlsplit(public_url).port
    except ValueError:
        return None
    if port is None:
        return None
    return read_open_token(open_token_file(port))
