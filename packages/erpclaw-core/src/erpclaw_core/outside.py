"""The outside door: a plugin may fetch a figure from the internet, but only from a host it named.

Every such call goes through `get_json`. The plugin names its hosts in its manifest
(`capabilities.network`); any other host is refused and nothing is sent. A connector whose
manifest allows a person host also reaches the one host the person named on its switch-on
card, in the books that store it, while those books' block (`for_books`) runs. Every result
carries its source: the host that answered and when. Recorded replies let tests play a
fixed answer without touching the network.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import inspect, select, text
from sqlalchemy.exc import NoSuchTableError

from . import common, dialect, outside_runs, plugins
from .db import DEMO_MARK, EVAL_MARK, owner

_SIZE_LIMIT = 1_000_000
_TIMEOUT_S = 10
_REPLAY_ENV = "ERPCLAW_OUTSIDE_REPLAY_DIR"
_KEY = re.compile(r"[A-Za-z0-9._-]+")


@dataclass(frozen=True)
class Fetched:
    data: object  # the parsed JSON; every number in it is a Decimal
    host: str  # the host that answered, in lower case
    fetched_at: datetime  # UTC, from common.now()


_books_marked: ContextVar[bool | None] = ContextVar("erpclaw_outside_books_marked", default=None)
_books_db_id: ContextVar[int | str | None] = ContextVar("erpclaw_outside_books_db_id", default=None)
# The host each switched-on app of these books stores as named by the person, by app; empty outside `for_books`.
_person_hosts: ContextVar[dict[str, str] | None] = ContextVar("erpclaw_outside_person_hosts", default=None)


def _stored_person_hosts(conn) -> dict[str, str]:
    """The person-named host of each switched-on app of these books that stores one; empty for books without them."""
    from . import models as m

    try:
        columns = {column["name"] for column in inspect(conn).get_columns("plugin_install")}
    except NoSuchTableError:
        return {}
    if "person_host" not in columns:
        return {}
    install = m.plugin_install
    rows = conn.execute(select(install.c.name, install.c.person_host).where(
        install.c.status == "installed", install.c.person_host.is_not(None))).all()
    return {name: host for name, host in rows}


@contextlib.contextmanager
def for_books(conn):
    """Tell this module whether these books carry the test or demo mark, until the block ends.

    `get_json` gets no database connection, so it cannot read the mark itself. When the
    replay directory is set, the mark decides whether a recorded reply is read (marked
    books) or the network is used (unmarked books). With the directory set, the books'
    database id is read too, so the keyed call can count its recorded replies per books.
    The host each switched-on app of these books stores as named by the person is read
    too: the host rule reaches it only inside this block.
    """
    marked = bool(conn.execute(select(owner.c.mark).where(owner.c.mark.in_((DEMO_MARK, EVAL_MARK)))).first())
    token = _books_marked.set(marked)
    db_id = None
    if os.environ.get(_REPLAY_ENV):
        db_id = dialect.books_identity(conn)
    id_token = _books_db_id.set(db_id)
    hosts_token = _person_hosts.set(_stored_person_hosts(conn))
    try:
        yield
    finally:
        _person_hosts.reset(hosts_token)
        _books_db_id.reset(id_token)
        _books_marked.reset(token)


class _ReplyTooLong(Exception):
    """The reply is over the size limit."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the caller treats the 3xx answer as a failure."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _send(url: str, timeout_s: float) -> bytes:
    """GET the URL and return the raw reply. A test replaces this to avoid the network."""
    request = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout_s) as response:
        if response.status != 200:
            raise urllib.error.HTTPError(url, response.status, response.reason, response.headers, None)
        body = response.read(_SIZE_LIMIT + 1)
    if len(body) > _SIZE_LIMIT:
        raise _ReplyTooLong(f"the reply is over {_SIZE_LIMIT} bytes")
    return body


def _deny(plugin: str, host: str) -> common.Refusal:
    return common.Refusal(f"Host '{host}' is not allowed for app '{plugin}'.", "host_not_allowed")


def _unavailable(host: str) -> common.Refusal:
    return common.Refusal(f"{host} did not answer. Nothing was changed.", "outside_unavailable")


def _reject_constant(value: str):
    raise ValueError(f"a reply holds {value}, not a number")


def _split(url: str):
    try:
        return urllib.parse.urlsplit(url)
    except ValueError:
        return None


def _host_of(url: str) -> str | None:
    parts = _split(url)
    if parts is None:
        return None
    try:
        host = parts.hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _shown_host(host: str | None, url: str) -> str:
    """What the refusal names: the host, or the address with its query string set aside."""
    if host:
        return host
    shown = url.split("#", 1)[0].split("?", 1)[0]
    if "://" in shown:
        scheme, _, rest = shown.partition("://")
        first, _, after = rest.partition("/")
        if "@" in first:
            shown = scheme + "://" + first.rsplit("@", 1)[-1] + ("", "/" + after)[bool(after)]
    return shown


def _check_key(replay_key: str) -> None:
    if not isinstance(replay_key, str) or replay_key.startswith(".") or not _KEY.fullmatch(replay_key):
        raise ValueError(
            f"bad replay_key {replay_key!r}: use letters, digits, dot, dash and underscore, not starting with a dot"
        )


def _with_params(url: str, params: dict | None) -> str:
    if not params:
        return url
    query = urllib.parse.urlencode(params)
    parts = urllib.parse.urlsplit(url)
    merged = f"{parts.query}&{query}" if parts.query else query
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, merged, parts.fragment))


def _parse(host: str, raw: bytes) -> object:
    if len(raw) > _SIZE_LIMIT:
        raise _unavailable(host)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _unavailable(host) from None
    try:
        return json.loads(text, parse_float=Decimal, parse_int=Decimal, parse_constant=_reject_constant)
    except ValueError:
        raise _unavailable(host) from None


def _allowed_hosts(plugin: str) -> list[str] | None:
    """The hosts the plugin may reach now, in lower case: its `capabilities.network`, then the
    host the person named for it in the books of the current `for_books` block, when its
    manifest allows a person host. The flag is read at each call, so a stored host of a
    manifest that no longer allows one is never reached. None for a plugin not loaded here.
    """
    plugins.load_plugins()
    owned = plugins.REGISTRY.plugins.get(plugin)
    if owned is None:
        return None
    names = [str(entry).lower() for entry in owned.manifest.capabilities.network]
    stored = (_person_hosts.get() or {}).get(plugin) if owned.manifest.person_host else None
    if stored and stored.lower() not in names:
        names.append(stored.lower())
    return names


def _allowed_host(plugin: str, url: str) -> str:
    """The address's host when it passes the door's rule; else `host_not_allowed`.

    The address must be `https`, with no user name or password in it and with port 443 or
    no port, and its host must equal an entry of the plugin's `capabilities.network`, or
    the one host the person named for it in these books (`_allowed_hosts`). Anything
    else is refused and nothing is sent. `get_json` and the keyed call share it.
    """
    names = _allowed_hosts(plugin)
    host = _host_of(url)
    parts = _split(url)
    try:
        port = parts.port if parts is not None else None
    except ValueError:
        port = "bad"
    if (
        names is None
        or parts is None
        or parts.scheme.lower() != "https"
        or parts.username is not None
        or parts.password is not None
        or port is not None and port != 443
        or host is None
        or host not in names
    ):
        raise _deny(plugin, _shown_host(host, url))
    return host


def get_json(plugin: str, url: str, params: dict | None = None, *, replay_key: str) -> Fetched:
    """Fetch JSON from one of the plugin's named hosts.

    The address must be `https`, with no user name or password in it and with port 443 or
    no port, and its host must equal an entry of the plugin's `capabilities.network`, or
    the host the person named for it in these books.
    Anything else is refused with `host_not_allowed` and nothing is sent. A call past the
    current run's budget is refused, before anything is sent or read back. A failed call is
    refused with `outside_unavailable`. Every number in the reply is a `Decimal`.
    """
    host = _allowed_host(plugin, url)
    _check_key(replay_key)
    outside_runs.take(plugin, host)
    replay_dir = os.environ.get(_REPLAY_ENV)
    if replay_dir:
        marked = _books_marked.get()
        if marked is None:
            raise RuntimeError(
                f"{_REPLAY_ENV} is set: wrap the call in outside.for_books(ctx.conn) "
                "so a recorded reply cannot reach the network by mistake"
            )
        if marked:
            try:
                raw = (Path(replay_dir) / host / f"{replay_key}.json").read_bytes()
            except OSError:
                raise _unavailable(host) from None
            return Fetched(data=_parse(host, raw), host=host, fetched_at=common.now())
    full_url = _with_params(url, params)
    try:
        raw = _send(full_url, _TIMEOUT_S)
    except common.Refusal:
        raise
    except Exception:
        raise _unavailable(host) from None
    return Fetched(data=_parse(host, raw), host=host, fetched_at=common.now())
