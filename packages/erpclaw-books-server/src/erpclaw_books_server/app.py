"""The web program and its start.

One Starlette program on one port, with one worker: the page routes, the
health check, and the tool server mounted last. The start runs the same
checks as the old chat, in the same order, then builds the program. Any
refusal prints its reason in one line and exits with 2; the server never
starts half.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from erpclaw_core import (admission, approvals, connector_keys, credentials, db, dialect, door, files, grants, outbox,
                          plugins, principals)
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.websockets import WebSocketClose

from . import areas, cards, due_work, kept, page, policy, settings as settings_mod, tools
from .cards import CardStore
from .settings import (Settings, StartupRefused, check_area_names, check_open_mode,
                       check_tool_names, is_loopback, one_line)
from .tools import PersonResolver

log = logging.getLogger(__name__)

FILE_BOOKS_STOP_SECONDS = 10  # how long a stop of file books waits for open requests before it ends them
LOG_KEPT = ("The newest rows of the books are still in the file that ends in -wal, beside the books file. Keep the two "
            "files together. The next start reads both.")

NOT_LOOPBACK = "The open page answers on a loopback address only."
NOT_DIRECT = "The open page answers direct requests only."
NOT_LOCAL_ORIGIN = "The open page answers requests from this machine only."

FORWARDED_HEADERS = frozenset({b"forwarded", b"x-forwarded-for",
                               b"x-forwarded-host", b"x-real-ip"})
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _is_event_stream(headers) -> bool:
    return any(name.lower() == b"content-type" and value.split(b";")[0].strip().lower() == b"text/event-stream"
               for name, value in headers or ())


def ends_event_streams(app):
    """The ASGI program `app`, whose event streams end with their last empty part also when the server stops.

    An open event stream of the tool server (a chat page that stays open) ends when the server stops: its library
    then returns without that last part, and the web server would print an error for each such stream. Here the
    stream gets its end before the server goes on to stop. Only while the server stops: the stop of the web server
    sets the flag of the stream library (`AppStatus.should_exit`) that ends the streams. An event stream left open
    with no stop, any other response that is left open, and any error that the program raises, stay as they are,
    so a real error is still printed."""
    from sse_starlette.sse import AppStatus

    async def wrapped(scope, receive, send):
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        stream = {"event_stream": False, "open": False}

        async def watched(message):
            if message["type"] == "http.response.start":
                stream["event_stream"] = _is_event_stream(message.get("headers"))
                stream["open"] = True
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                stream["open"] = False
            await send(message)

        await app(scope, receive, watched)
        if stream["event_stream"] and stream["open"] and AppStatus.should_exit:
            stream["open"] = False
            await send({"type": "http.response.body", "body": b"", "more_body": False})

    return wrapped


def host_is_loopback(value: str) -> bool:
    """Whether one Host header value names a loopback address (127.0.0.1,
    ::1 or localhost), with any port or none.

    ``[::1]:8001`` is an IPv6 address in brackets with a port; a value with
    two colons or more and no brackets is a bare IPv6 address with no port;
    anything else is ``name`` or ``name:port``. A port is digits.
    """
    text = value.strip()
    port: str | None = None
    if text.startswith("["):
        name, sep, rest = text[1:].partition("]")
        if not sep or (rest and not rest.startswith(":")):
            return False
        if rest:
            port = rest[1:]
        try:
            if ipaddress.ip_address(name).version != 6:
                return False
        except ValueError:
            return False
    elif text.count(":") > 1:
        name = text
    else:
        name, sep, rest = text.partition(":")
        if sep:
            port = rest
    if port is not None and not (port.isascii() and port.isdigit()):
        return False
    return bool(name) and is_loopback(name)


def origin_is_loopback(value: str) -> bool:
    """Whether one Origin header value names a loopback address (127.0.0.1,
    ::1 or localhost), on any port. ``null`` and anything unreadable are
    not loopback."""
    try:
        host = urlsplit(value.strip()).hostname
    except ValueError:
        return False
    return bool(host) and is_loopback(host)


class LoopbackHostOnly:
    """The open mode's check of each request, on every route.

    A request whose Host header names anything but a loopback address gets
    403. So does a request that carries a forwarded header (``Forwarded``,
    ``X-Forwarded-For``, ``X-Forwarded-Host`` or ``X-Real-IP``): a proxy
    that hides the outside Host behind a loopback one still shows these.
    A write (POST, PUT, PATCH or DELETE) or a websocket whose ``Origin``
    is present and not a loopback address is refused too. A websocket is
    closed with 1008 instead of 403.

    The start check (``check_open_mode``) reads the listen and public
    addresses once. A proxy or a tunnel in front of the loopback port passes
    the outside name in the Host header, so each request shows it.

    A request with no Host header is answered. HTTP/1.1 requires the header,
    so a browser, a proxy and a tunnel always send one; a client that leaves
    it out could as well write a loopback name in it. A write or a websocket
    with no Origin header is answered for the same reason; the runner and
    the chat program send none.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = [(key.lower(), value.decode("latin-1"))
                       for key, value in scope.get("headers") or []]
            refused = self._refused(scope, headers)
            if refused is not None:
                if scope["type"] == "http":
                    await JSONResponse({"error": refused}, status_code=403)(
                        scope, receive, send)
                else:
                    await WebSocketClose(code=1008)(scope, receive, send)
                return
        await self.app(scope, receive, send)

    @staticmethod
    def _refused(scope, headers: list[tuple[bytes, str]]) -> str | None:
        """The refusal reason for one request, or None when it may pass."""
        hosts = [value for key, value in headers if key == b"host"]
        if not all(host_is_loopback(host) for host in hosts):
            return NOT_LOOPBACK
        if any(key in FORWARDED_HEADERS for key, _ in headers):
            return NOT_DIRECT
        if scope["type"] == "websocket" or scope.get("method") in WRITE_METHODS:
            origins = [value for key, value in headers if key == b"origin"]
            if any(not origin_is_loopback(origin) for origin in origins):
                return NOT_LOCAL_ORIGIN
        return None


class BooksTokenVerifier:
    """The engine's own token for a person, checked against the books."""

    def __init__(self, engine, resource: str):
        self._engine = engine
        self._resource = resource

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            with db.read_only(self._engine) as conn:
                principal = principals.authenticate(conn, token)
                if dialect.second_person(conn, principal["name"]):
                    return None  # the one-person rule on SQLite
        except Refusal:
            return None
        return AccessToken(token=token, client_id=principal["id"], scopes=[],
                           subject=principal["id"], resource=self._resource)


ACCESS_TOKEN_MARK = "[redacted]"

_PAGE_PATH_RE = re.compile(r"/a/[^/\s\"?#]+")
_CARD_PATH_RE = re.compile(r"/api/cards/[^/\s\"?#]+")
_UPLOAD_QUERY_RE = re.compile(r"/upload/?\?\S*")
_QUERY_TOKEN_RE = re.compile(r"([?&]token=)[^&\s\"#]+")


def redact_page_tokens(text: str) -> str:
    """Replace each page token in access-log text by a fixed mark. The
    token is the path segment after ``/a/`` or ``/api/cards/``; the rest
    of the path (``/yes``, ``/no``, ``/change``) stays. Every ``token=``
    query value is replaced too, wherever it sits in the query: a request
    that never reaches the gate (refused by the open-mode check, or on a
    path without the gate) is logged with its query. An upload carries one
    file per request. Strip its whole query so a repeated or URL-encoded
    parameter cannot disclose the supplied name."""
    text = _UPLOAD_QUERY_RE.sub("/upload?file=1", text)
    text = _PAGE_PATH_RE.sub("/a/" + ACCESS_TOKEN_MARK, text)
    text = _CARD_PATH_RE.sub("/api/cards/" + ACCESS_TOKEN_MARK, text)
    return _QUERY_TOKEN_RE.sub(r"\1" + ACCESS_TOKEN_MARK, text)


class RedactPageTokens(logging.Filter):
    """Redact page tokens in uvicorn's access log, which stays on. The
    token sits in the request path, in the record's arguments; other
    paths pass through, and no record is dropped."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_page_tokens(record.msg)
        args = record.args
        if isinstance(args, dict):
            for key, value in args.items():
                if isinstance(value, str):
                    args[key] = redact_page_tokens(value)
        elif isinstance(args, (tuple, list)):
            record.args = tuple(redact_page_tokens(value)
                                if isinstance(value, str) else value
                                for value in args)
        return True


def install_access_log_filter() -> None:
    """Attach the page-token filter to uvicorn's access logger, once."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, RedactPageTokens) for item in access.filters):
        access.addFilter(RedactPageTokens())


@dataclass
class BuiltApp:
    """The built server: the web program, the tool server, and their state."""

    app: Starlette
    mcp_server: object
    store: CardStore
    settings: Settings
    engine: object
    due_state: due_work.DueWorkState


def build_app(engine, *, settings: Settings | None = None,
              person_resolver: PersonResolver | None = None,
              valid_for: timedelta | float | int = approvals.VALID_FOR) -> BuiltApp:
    """Build the server on open books. Refuses with a reason when a listed
    tool name is not an action, when a start area is not a tool area, or
    when the open page misses a condition. ``valid_for`` is a card's life
    only when its card names no expiry of its own."""
    install_access_log_filter()
    plugins.load_plugins()
    resolved = settings or settings_mod.load()
    check_tool_names(resolved.tools, REGISTRY.contracts)
    check_area_names(resolved.start_areas, areas.known_areas())
    check_open_mode(resolved, door.books_marked(engine))
    validity = cards.normalize_valid_for(valid_for)
    store = CardStore()
    kept_set = kept.start(engine, resolved)  # None while the loader is off
    mcp_server = tools.build_mcp_server(engine, resolved, store,
                                        person_resolver=person_resolver,
                                        valid_for=validity, kept=kept_set)
    resource = f"{resolved.public_url}/mcp"
    mcp_app = mcp_server.streamable_http_app(
        host=resolved.host,
        token_verifier=BooksTokenVerifier(engine, resource),
        auth=AuthSettings(issuer_url=resolved.public_url, resource_server_url=resource,
                          required_scopes=None, validate_token_resource=False))

    async def mcp_transport(scope, receive, send):
        # The SDK logs unknown session IDs. Send a fixed, invalid ID through its normal
        # authentication and expired-session handling when the header holds a credential.
        if scope["type"] == "http":
            headers = [
                (name, b"invalid" if name.lower() == b"mcp-session-id" and credentials.check(value.decode("latin-1"))
                 else value)
                for name, value in scope["headers"]
            ]
            scope = {**scope, "headers": headers}
        await mcp_app(scope, receive, send)

    async def health(request) -> JSONResponse:
        return JSONResponse({"ok": True})

    due_state = due_work.DueWorkState()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        try:
            async with mcp_server.session_manager.run():
                # The sweeper delivers due mail while the server runs and stops
                # with it; a failed pass is kept as row state and logged, never
                # raised into a request or an approval.
                with outbox.delivery_driver(engine):
                    timer = asyncio.ensure_future(due_work.run_daily_loop(
                        engine, resolved, due_state, notify=due_work.log_chat_sender))
                    try:
                        yield
                    finally:
                        timer.cancel()
                        try:
                            await timer
                        except asyncio.CancelledError:
                            pass
        finally:
            # Last, when nothing here writes any more: file books hold every row in the one file.
            if not dialect.settle_books_file(engine):
                log.warning(LOG_KEPT)

    app = Starlette(routes=[*page.page_routes(engine, resolved, store, validity, due_state),
                            *page.exports_routes(engine, resolved),
                            *page.upload_routes(engine, resolved),
                            *page.documents_routes(engine, resolved),
                            *policy.policy_routes(engine, resolved),
                            Route("/health", health, methods=["GET"]),
                            Mount("/", app=ends_event_streams(mcp_transport))],
                    middleware=[Middleware(LoopbackHostOnly)] if resolved.open_page else [],
                    lifespan=lifespan)
    return BuiltApp(app=app, mcp_server=mcp_server, store=store, settings=resolved,
                    engine=engine, due_state=due_state)


UNSIGNED_KEYS_WORDS = ("These demo books hold an app that is not signed, so this server takes no connector keys. "
                       "Start it without --connector-keys-fd.")


def _holds_unsigned_app() -> bool:
    """Whether the books this process opens were made as demo books and hold an approval with no signature:
    rows only, read before any app's code is imported. The Store build asks nothing of the books here: its
    loader refuses every outside app before an import."""
    from erpclaw_core.manifest import build_record

    try:
        if build_record().store_build:
            return False
    except Exception:  # noqa: BLE001 (an unreadable build record refuses at the load; the books are asked)
        pass
    approvals, demo = admission.process_books_approvals()
    return demo and any(not approval.signature_id for approval in approvals)


def demo_start_line(engine) -> str | None:
    """The one line of a real start on books made as demo books: DEMO BOOKS, with the title and version of each
    app that is not signed. None on any other books."""
    with db.read_only(engine) as conn:
        if not db.demo_from_birth(conn):
            return None
    unsigned = [f"{REGISTRY.plugins[name].title or name} {REGISTRY.plugins[name].version}"
                for name in REGISTRY.order if plugins.verified_signature(name) == ""]
    if not unsigned:
        return "DEMO BOOKS."
    return f"DEMO BOOKS. Unsigned app{'s' if len(unsigned) > 1 else ''}: {', '.join(unsigned)}."


def prepare(*, for_start: bool = False, connector_keys_fd: int | None = None) -> BuiltApp:
    """Run the start checks in order, then build the server.

    For a real start (``for_start``) in the open mode, mint the open-mode
    token of the start and write it to its 0600 file before the server
    listens. A check (``--check``) mints nothing and writes nothing.

    For a real start with ``connector_keys_fd``, read the one connector-keys
    document from the descriptor right after the plugins load, close it, and
    keep the keys in memory only. A check takes no connector keys. Demo books that hold an app that is not
    signed take no connector keys: that is told from the books' rows before the load, which runs the app's
    code, and the descriptor is then never read.
    """
    if connector_keys_fd is not None and not for_start:
        raise StartupRefused("A check takes no connector keys.")
    resolved = settings_mod.load()
    if connector_keys_fd is not None and _holds_unsigned_app():
        raise StartupRefused(UNSIGNED_KEYS_WORDS)
    try:
        plugins.load_plugins()
    except Exception as exc:
        raise StartupRefused(one_line(exc)) from None
    if connector_keys_fd is not None:
        if plugins.unsigned_loaded():  # an approval written after the look above
            raise StartupRefused(UNSIGNED_KEYS_WORDS)
        try:
            connector_keys.install(connector_keys.read_keys_from_fd(connector_keys_fd))
        except connector_keys.KeysUnreadable as exc:
            raise StartupRefused(str(exc)) from None
        except connector_keys.KeysInvalid as exc:
            raise StartupRefused(str(exc)) from None
    try:
        engine = db.make_engine()
    except (db.RoleRefused, db.ForeignBooks, dialect.SqliteRefused) as exc:
        raise StartupRefused(one_line(exc)) from None
    except Exception:
        raise StartupRefused("The books cannot be opened.") from None
    if not dialect.is_sqlite(engine):
        # SQLite books have no roles to validate. Foreign books still refuse above.
        try:
            grants.validate_runtime_session(engine)
        except Exception as exc:
            # A left-out app's tables fail the role check; the words that name the app come first.
            try:
                plugins.check_left_out(engine)
            except plugins.BooksRefused as left_out:
                raise StartupRefused(one_line(left_out)) from None
            except Exception:  # noqa: BLE001 (these books cannot be read for it: the role check's words stand)
                pass
            raise StartupRefused(one_line(exc)) from None
    try:
        plugins.check_installed(engine)
    except Exception as exc:
        raise StartupRefused(one_line(exc)) from None
    try:
        files.check_root(engine)
    except Exception as exc:
        raise StartupRefused(one_line(exc)) from None
    try:
        door.books(engine)
    except Exception as exc:
        raise StartupRefused(one_line(exc)) from None
    if for_start and resolved.open_page:
        token = settings_mod.mint_open_token()
        settings_mod.write_open_token(settings_mod.open_token_file(resolved.port), token)
        resolved = replace(resolved, open_token=token)
    return build_app(engine, settings=resolved)


def print_check(built: BuiltApp) -> None:
    """Print the settings without any secret. The database address only
    through ``db.safe_url``; a token is never printed. The last line says
    whether this engine is the Store build, from its build record."""
    from erpclaw_core.manifest import build_record

    shown = built.settings
    print(f"listen={shown.listen}")
    print(f"public_url={shown.public_url}")
    print("tools=" + ("all" if shown.tools is None else ",".join(shown.tools)))
    print(f"link_request={shown.link_request}")
    print(f"due_hour={shown.due_hour}")
    print(f"open_page={'on' if shown.open_page else 'off'}")
    print(f"database={db.safe_url(db.database_url())}")
    print(f"store_build={'on' if build_record().store_build else 'off'}")


def stop_options(engine) -> dict:
    """How the web server stops, as options for its run.

    File books stop in order when their window closes too, so that the
    stop empties their log: the hang-up signal, which would end the
    program at once, becomes the stop signal, unless the start was told
    to ignore it. An open request cannot keep such a stop waiting for
    ever. PostgreSQL books keep the web server's own ways.
    """
    if not dialect.is_sqlite(engine):
        return {}
    if signal.getsignal(signal.SIGHUP) is signal.SIG_DFL:
        signal.signal(signal.SIGHUP, lambda _signum, _frame: signal.raise_signal(signal.SIGTERM))
    return {"timeout_graceful_shutdown": FILE_BOOKS_STOP_SECONDS}


USAGE = ("usage: erpclaw-books-server [--check] [--apps-dir DIR] [--connector-keys-fd N] "
         "| --print-connectors | --check-app WHEEL --backup DIR")


def main(argv: list[str] | None = None) -> int:
    """Start the server, check the start and print the settings, print the connectors, or check one app file."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--check-app"]:
        if len(args) != 4 or args[2] != "--backup" or any(not a or a.startswith("-") for a in (args[1], args[3])):
            print(USAGE, file=sys.stderr)
            return 2
        # One JSON answer on stdout, for a success and for a refusal alike; progress goes to stderr.
        answer = admission.run_check_app(Path(args[1]), backup=Path(args[3]),
                                         progress=lambda line: print(line, file=sys.stderr, flush=True))
        print(json.dumps(answer))
        return 0
    if "--print-connectors" in args:
        if args != ["--print-connectors"]:
            print(USAGE, file=sys.stderr)
            return 2
        try:
            plugins.load_plugins()
            document = connector_keys.connector_list()
        except Exception as exc:
            print(one_line(exc), file=sys.stderr)
            return 2
        print(json.dumps(document))
        return 0
    check = False
    keys_fd: int | None = None
    seen_keys = False
    apps_dir: str | None = None
    i, ok = 0, True
    while ok and i < len(args):
        arg = args[i]
        i += 1
        if arg == "--check" and not check:
            check = True
        elif arg == "--apps-dir" and apps_dir is None and i < len(args) and args[i] and not args[i].startswith("-"):
            apps_dir = args[i]
            i += 1
        elif arg == "--connector-keys-fd" and not seen_keys and i < len(args):
            seen_keys = True
            try:
                keys_fd = int(args[i], 10)
            except ValueError:
                ok = False
            i += 1
        else:
            ok = False
    if not ok:
        print(USAGE, file=sys.stderr)
        return 2
    if apps_dir is not None:
        refusal = admission.outside_apps_refusal()
        if refusal is not None:
            print(refusal)
            return 2
        admission.set_approved_root(Path(apps_dir))
    try:
        built = prepare(for_start=not check, connector_keys_fd=keys_fd)
    except StartupRefused as exc:
        print(one_line(exc))
        return 2
    if check:
        print_check(built)
        return 0
    if built.settings.open_page:
        if sys.stdout.isatty():
            print(f"Open page: {built.settings.public_url}/waiting"
                  f"?token={built.settings.open_token}")
        else:
            print(f"Open page: {built.settings.public_url}/waiting")
            print(f"Open token file: {settings_mod.open_token_file(built.settings.port)}")
    demo_line = demo_start_line(built.engine)
    if demo_line is not None:
        print(demo_line)
    uvicorn.run(built.app, host=built.settings.host, port=built.settings.port, workers=1,
                **stop_options(built.engine))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
