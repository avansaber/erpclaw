"""The keyed outside call: a connector's GET and POST with the key in a header.

Each connector declares the names of its keys in its manifest; the values live only in
memory, handed to the server when it starts. Only the app whose code is running reads its
own keys, and only through `call`. `call` sends at most one request for the data (plus one
token request for `auth="token"`): the key, or a token drawn with it, travels in a header,
never in the address: `Authorization` unless the connector names another in its manifest's
`key_header`. The address passes the outside door's host rule first: `https`, no user name
or password in it, port 443 or none, and the host one of the plugin's named network hosts
or the one host the person named for it in these books.

Answers come back as `Answer`: a 2xx with its JSON, or a 4xx for the caller to read (a
refused key, a rate limit). Anything without an answer (a timeout, a connection fault, a
redirect, a 5xx, a body over the size limit) is refused: a GET with
`outside_unavailable`, a POST with `outside_no_answer`, whose outcome the caller keeps as
unknown. No key, token or password ever reaches a refusal, a log, the books, an answer,
an exception or a `repr`.

When the replay directory is set, marked books read recorded replies instead of sending:
one folder for each host, one file for each call in call order. The count of calls lives
in one small file for each books under the data root, so it survives a server restart.

`refusal_for` turns a refused answer into the one refusal for its status, so every caller
refuses a refused key, a rate limit and an unreadable answer with the same words.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from . import approval_scope, common, connector_keys, outside, outside_runs, plugins
from .common import Refusal
from .db import data_root
from .secrets import SecretValue

_METHODS = ("GET", "POST")
_AUTH_MODES = ("bearer", "basic", "address", "token")
_IDEMPOTENCY_NAMES = ("Idempotency-Key", "PayPal-Request-Id")
_SIZE_LIMIT = 5_000_000
_TOKEN_EARLY_S = 60
_COUNT_KEEP_S = 86400


@dataclass(frozen=True)
class Answer:
    status: int  # the provider's status; 200 for a recorded reply
    data: object | None  # the parsed JSON (every number a Decimal); None when it is not JSON
    host: str  # the host that answered, in lower case
    fetched_at: datetime  # UTC, from common.now()


@dataclass(frozen=True, repr=False)
class _KeyedRequest:
    method: str
    url: str  # built here; never holds a credential
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    timeout_s: float

    def __repr__(self):
        return f"_KeyedRequest({self.method} {self.url})"


_token_cache: dict[tuple[str, str], tuple[SecretValue, datetime]] = {}


_NO_JSON = object()


def _try_json(raw: bytes):
    """The parsed body, or `_NO_JSON` when it is not JSON. Every number is a Decimal."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _NO_JSON
    try:
        return json.loads(text, parse_float=Decimal, parse_int=Decimal, parse_constant=outside._reject_constant)
    except ValueError:
        return _NO_JSON


def _json_or_none(raw: bytes):
    data = _try_json(raw)
    return None if data is _NO_JSON else data


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _no_answer(host: str, method: str) -> Refusal:
    if method == "POST":
        return Refusal(f"{host} did not answer. The request may have reached it; nothing was changed in your books.",
                       "outside_no_answer")
    return outside._unavailable(host)


def _no_key(owned: plugins.Plugin, key_name: str) -> Refusal:
    title = owned.title or owned.name
    return Refusal(f"No {key_name.replace('_', ' ')} is set for {title}. Add it in the ERPClaw app's settings.",
                   "no_key")


def _key_value(plugin: str, key_name: str) -> str | None:
    """The stored key, or None when it is not set."""
    found = connector_keys._get(plugin, key_name)
    return None if found is None else found._value


def _secret_name(key_name: str) -> str:
    """The second key of `auth="token"`: the client secret beside the client id."""
    return key_name[: -len("_id")] + "_secret" if key_name.endswith("_id") else key_name + "_secret"


def _idempotency_header(idempotency) -> tuple[str, str] | None:
    if idempotency is None:
        return None
    try:
        name, value = idempotency
    except (TypeError, ValueError):
        raise ValueError("idempotency must be a (name, value) pair") from None
    if name not in _IDEMPOTENCY_NAMES:
        raise ValueError(f"idempotency header must be one of {', '.join(_IDEMPOTENCY_NAMES)}, not {name!r}")
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise ValueError("idempotency value must be a single-line string")
    return (name, value)


def _body_bytes(form, json_body) -> tuple[bytes | None, str | None]:
    if form is not None:
        return urllib.parse.urlencode(form).encode("utf-8"), "application/x-www-form-urlencoded"
    if json_body is not None:
        return json.dumps(json_body).encode("utf-8"), "application/json"
    return None, None


def _without_userinfo(address: str) -> str:
    """The address with any user name and password taken out; "" when it has no host part."""
    scheme, sep, rest = address.partition("://")
    if not sep:
        return ""
    authority, slash, rest_path = rest.partition("/")
    if "@" in authority:
        authority = authority.rsplit("@", 1)[-1]
    return scheme + "://" + authority + (slash + rest_path if slash else "")


def _address_request(plugin: str, key_text: str, url: str) -> tuple[str, str, str]:
    """The (host, request address, Basic credential) for `auth="address"`.

    The key is the access address, which holds the user and the password; `url` is a path
    relative to it. The request address never holds the user or the password: they travel
    in the `Authorization` header only.
    """
    relative = outside._split(url)
    if relative is not None and (relative.scheme or relative.netloc):
        raise ValueError("with auth 'address', the url is a path relative to the key's address")
    host = outside._allowed_host(plugin, _without_userinfo(key_text))
    key_parts = outside._split(key_text)
    user = urllib.parse.unquote(key_parts.username) if key_parts is not None and key_parts.username else ""
    key_secret_part = urllib.parse.unquote(key_parts.password) if key_parts is not None and key_parts.password else ""
    base = key_parts.path.rstrip("/") if key_parts is not None else ""
    rel_path = (relative.path if relative is not None else "").lstrip("/")
    query = relative.query if relative is not None else ""
    netloc = (key_parts.hostname if key_parts is not None else None) or host
    try:
        port = key_parts.port if key_parts is not None else None
    except ValueError:
        port = None
    if port is not None:
        netloc += f":{port}"
    request_url = urllib.parse.urlunsplit(("https", netloc, base + "/" + rel_path, query, ""))
    return host, request_url, "Basic " + _b64(f"{user}:{key_secret_part}")


def _send_keyed(request: _KeyedRequest) -> tuple[int, bytes]:
    """Send one request and return its (status, body). A test replaces this to avoid the network."""
    req = urllib.request.Request(request.url, data=request.body, headers=dict(request.headers), method=request.method)
    opener = urllib.request.build_opener(outside._NoRedirect)
    try:
        with opener.open(req, timeout=request.timeout_s) as response:
            return (response.status, response.read(_SIZE_LIMIT + 1))
    except urllib.error.HTTPError as err:
        if err.code is None:
            raise
        return (err.code, err.read(_SIZE_LIMIT + 1))


def _exchange(request: _KeyedRequest, host: str, method: str) -> Answer:
    """Send the data request and read its answer: a 2xx with JSON, a 4xx as it is, else no answer.

    A "no answer" refusal for a host that did answer carries the status in `http_status`,
    so a caller can tell an answer it cannot use from a host it did not reach.
    """
    try:
        status, body = _send_keyed(request)
    except Exception:
        raise _no_answer(host, method) from None
    if len(body) <= _SIZE_LIMIT:
        if 200 <= status <= 299:
            data = _try_json(body)
            if data is not _NO_JSON:
                return Answer(status, data, host, common.now())
        elif 400 <= status <= 499:
            return Answer(status, _json_or_none(body), host, common.now())
    refusal = _no_answer(host, method)
    refusal.http_status = status
    raise refusal


def _token_bearer(plugin: str, host: str, token_path: str, id_text: str, secret_text: str, method: str) -> str | Answer:
    """The bearer token for `auth="token"`: kept in memory, or drawn with one POST.

    A 4xx of the token request is the call's answer, and the data call is not made. Any
    other failure is no answer, as for the data call itself.
    """
    path = token_path if token_path.startswith("/") else "/" + token_path
    token_url = f"https://{host}{path}"
    cached = _token_cache.get((plugin, token_url))
    if cached is not None and common.now() < cached[1]:
        return cached[0]._value
    request = _KeyedRequest("POST", token_url, (
        ("Authorization", "Basic " + _b64(f"{id_text}:{secret_text}")),
        ("Accept", "application/json"),
        ("Content-Type", "application/x-www-form-urlencoded")), b"grant_type=client_credentials", outside._TIMEOUT_S)
    try:
        status, body = _send_keyed(request)
    except Exception:
        raise _no_answer(host, method) from None
    if len(body) > _SIZE_LIMIT:
        raise _no_answer(host, method) from None
    if 400 <= status <= 499:
        return Answer(status, _json_or_none(body), host, common.now())
    if not 200 <= status <= 299:
        raise _no_answer(host, method) from None
    data = _try_json(body)
    if data is _NO_JSON or not isinstance(data, dict):
        raise _no_answer(host, method) from None
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        raise _no_answer(host, method) from None
    lifetime = data.get("expires_in")
    seconds = int(lifetime) if isinstance(lifetime, Decimal) else None
    if seconds is not None and seconds > _TOKEN_EARLY_S:
        try:
            until = common.now() + timedelta(seconds=seconds - _TOKEN_EARLY_S)
        except OverflowError:
            until = None
        if until is not None:
            _token_cache[(plugin, token_url)] = (SecretValue(token), until)
    return token


def _slug(path: str) -> str:
    """The path as a recorded reply names it: no leading slash, `/` and `_` as `-`, no query."""
    return path.lstrip("/").replace("/", "-").replace("_", "-")


def reply_file_name(method: str, path: str, n: int, *, tag: str | None = None) -> str:
    """The recorded reply's file name for one call: `<METHOD>-<path>[-<tag>]-n<k>.json`.

    `<path>` is the call's path: a leading `/` is dropped, each `/` and `_` becomes `-`,
    and the query is never part of the name. For an `"address"` call it is the path
    relative to the key's address. The count `<k>` numbers the calls with this host,
    method and path in these books, starting at 1; the tag is not part of the count.
    """
    return f"{method}-{_slug(path)}" + (f"-{tag}" if tag else "") + f"-n{n}.json"


def refusal_for(answer: Answer) -> Refusal | None:
    """The refusal for a provider's answer, or None when the caller reads the answer itself.

    A 401 refuses `key_refused`: the provider would not take the key. A 429 refuses
    `rate_limited`: too many calls were made. Another 4xx refuses `provider_refused`,
    unless its body cannot be read, which refuses `provider_answer_bad`. A 2xx is for
    the caller and answers None. No text quotes the provider's message: an error text can
    quote part of a key.
    """
    if answer.status == 401:
        return Refusal("The provider refused this key. Check it in the ERPClaw app's settings.",
                       "key_refused")
    if answer.status == 429:
        return Refusal("The provider is limiting calls right now. Try again later.", "rate_limited")
    if answer.data is None:
        return Refusal("The provider's answer could not be read; nothing was changed.",
                       "provider_answer_bad")
    if 400 <= answer.status <= 499:
        return Refusal("The provider refused the request; nothing was changed.", "provider_refused")
    return None


def _drop_old_counts(folder: Path) -> None:
    """Remove the count files the runs of earlier days left behind."""
    cutoff = time.time() - _COUNT_KEEP_S
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                os.unlink(entry.path)
        except OSError:
            continue


def _next_count(db_id: int, key: str) -> int:
    """The next sequence number for this books and call shape, counted in the books' file.

    The file lives under the data root, named by the books' database id, so the count
    survives a server restart. It is written through a temporary file and `os.replace`.
    """
    folder = data_root() / "outside-replay"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{db_id}.json"
    try:
        counts = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        counts = {}
    if not isinstance(counts, dict):
        counts = {}
    raw = counts.get(key, 0)
    number = raw + 1 if isinstance(raw, int) and raw >= 0 else 1
    counts[key] = number
    fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=f".{db_id}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(counts, handle)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    _drop_old_counts(folder)
    return number


def _replay_folder_host(owned: plugins.Plugin, replay_dir: str) -> tuple[str, str]:
    """The (host, folder) for an `auth="address"` call with no key: the one host it may reach with a folder,
    a named network host or the host the person named for it in these books."""
    try:
        folders = {entry.name.lower(): entry.name for entry in os.scandir(replay_dir) if entry.is_dir()}
    except OSError:
        folders = {}
    hits = []
    for entry in outside._allowed_hosts(owned.name) or []:
        folder = folders.get(entry)
        if folder is not None and folder not in [found for _, found in hits]:
            hits.append((entry, folder))
    if len(hits) > 1:
        raise ValueError(
            f"more than one recorded folder matches app {owned.name!r}: "
            f"{', '.join(sorted(found for _, found in hits))}")
    if not hits:
        network = [str(entry).lower() for entry in owned.manifest.capabilities.network]
        raise outside._unavailable(network[0] if network else owned.name)
    return hits[0]


def _replay(plugin: str, owned: plugins.Plugin, auth: str, method: str, url: str, replay_tag: str | None,
            db_id: int, replay_dir: str, host: str | None) -> Answer:
    """The recorded reply: nothing is sent and no key is needed. The count moves every call."""
    folder = None
    if auth == "address":
        relative = outside._split(url)
        path_text = relative.path if relative is not None else url
        if host is None:
            host, folder = _replay_folder_host(owned, replay_dir)
            outside_runs.take(plugin, host)
    else:
        parts = outside._split(url)
        path_text = parts.path if parts is not None else ""
    slug = _slug(path_text)
    try:
        number = _next_count(db_id, f"{host}|{method}|{slug}")
    except OSError:
        raise _no_answer(host, method) from None
    name = reply_file_name(method, path_text, number, tag=replay_tag)
    try:
        raw = (Path(replay_dir) / (folder or host) / name).read_bytes()
    except OSError:
        raise _no_answer(host, method) from None
    data = _try_json(raw)
    if data is _NO_JSON:
        raise _no_answer(host, method) from None
    return Answer(200, data, host, common.now())


def _send_live(plugin: str, owned: plugins.Plugin, key_name: str, secret_name: str | None, auth: str, method: str,
               url: str, params: dict | None, form, json_body, idempotency: tuple[str, str] | None,
               token_path: str | None, host: str | None, address_key: str | None) -> Answer:
    """The live request: the key from the store, one send. The host rule passed already.

    The key goes in the connector's `key_header`. In `Authorization` it carries its scheme
    (`Bearer`, `Basic`); in any other header it is sent as it is, or the drawn token for
    `auth="token"`. An access address always sends its user and password in `Authorization`.
    """
    header = "Authorization" if auth == "address" else owned.manifest.key_header
    schemed = header.lower() == "authorization"
    if auth == "address":
        if address_key is None:
            raise _no_key(owned, key_name)
        host, request_url, credential = _address_request(plugin, address_key, url)
    else:
        request_url = url
        if auth == "token":
            id_text = _key_value(plugin, key_name)
            if id_text is None:
                raise _no_key(owned, key_name)
            secret_text = _key_value(plugin, secret_name or "")
            if secret_text is None:
                raise _no_key(owned, secret_name or "")
            bearer = _token_bearer(plugin, host, token_path or "", id_text, secret_text, method)
            if isinstance(bearer, Answer):
                return bearer
            credential = f"Bearer {bearer}" if schemed else bearer
        else:
            key_text = _key_value(plugin, key_name)
            if key_text is None:
                raise _no_key(owned, key_name)
            if not schemed:
                credential = key_text
            else:
                credential = f"Bearer {key_text}" if auth == "bearer" else "Basic " + _b64(key_text)
    headers = [(header, credential), ("Accept", "application/json")]
    body, content_type = _body_bytes(form, json_body)
    if content_type is not None:
        headers.append(("Content-Type", content_type))
    if idempotency is not None:
        headers.append(idempotency)
    request = _KeyedRequest(method, outside._with_params(request_url, params), tuple(headers), body,
                            outside._TIMEOUT_S)
    return _exchange(request, host, method)


def call(plugin: str, key_name: str, method: str, url: str, *, auth: str = "bearer", params: dict | None = None,
         form=None, json_body=None, idempotency: tuple[str, str] | None = None, token_path: str | None = None,
         replay_tag: str | None = None) -> Answer:
    """Send one keyed GET or POST to one of the plugin's hosts, and read its answer.

    `key_name` is one of the plugin's declared key names. `auth` is `"bearer"`
    (`Authorization: Bearer`), `"basic"` (the key as `Authorization: Basic`), `"address"`
    (the key is an access address holding a user and a password, `url` a path relative to
    it, the user and password sent as `Authorization: Basic`), or `"token"` (the key names
    the client id beside a client secret; one POST draws a bearer token first, kept in
    memory). A connector whose manifest names another `key_header` gets the key, or the
    drawn token, as it is in that header instead. A POST carries `form` pairs or a
    `json_body`, never both; `params` go into the query; `idempotency` is one
    `(name, value)` header; `replay_tag` names the recorded reply beside the call order.

    A 2xx answers with its JSON, a 4xx as it is for the caller to read. Without an answer
    a GET refuses `outside_unavailable` and a POST refuses `outside_no_answer`. Anything
    else about the call is a fault in the caller and raises `ValueError`.

    Only the running app reads its own keys: inside another app's contract, metric or
    service the call raises `ValueError` before the host rule, the replay or any key read.
    With no app running (a start, a key check outside the books) it passes.
    """
    running = approval_scope.running_app()
    if running is not None and running != plugin:
        raise ValueError(f"app {running!r} asked for the key {key_name!r} of app {plugin!r}")
    if method not in _METHODS:
        raise ValueError(f"method must be GET or POST, not {method!r}")
    if auth not in _AUTH_MODES:
        raise ValueError(f"auth must be one of {', '.join(_AUTH_MODES)}, not {auth!r}")
    if form is not None and json_body is not None:
        raise ValueError("form and json_body cannot be combined")
    if method == "GET" and (form is not None or json_body is not None):
        raise ValueError("a GET carries no body")
    if replay_tag is not None:
        outside._check_key(replay_tag)
    if auth == "token" and token_path is None:
        raise ValueError("auth 'token' needs token_path")
    header = _idempotency_header(idempotency)
    plugins.load_plugins()
    owned = plugins.REGISTRY.plugins.get(plugin)
    declared = tuple(getattr(owned.manifest, "key_names", ()) or ()) if owned is not None else ()
    if owned is None or key_name not in declared:
        raise ValueError(f"{key_name!r} is not a declared key of app {plugin!r}")
    secret_name = None
    if auth == "token":
        secret_name = _secret_name(key_name)
        if secret_name not in declared:
            raise ValueError(f"{secret_name!r} is not a declared key of app {plugin!r}")
    # The host rule first, one check for the live send and the replay alike. For `auth="address"`
    # the host comes from the key's address; without a key it stays unknown here (a live call then
    # refuses `no_key`; a replayed one takes it from the one matching folder).
    address_key = _key_value(plugin, key_name) if auth == "address" else None
    if auth == "address":
        host = outside._allowed_host(plugin, _without_userinfo(address_key)) if address_key is not None else None
    else:
        host = outside._allowed_host(plugin, url)
    if host is not None:
        outside_runs.take(plugin, host)
    replay_dir = os.environ.get(outside._REPLAY_ENV)
    if replay_dir:
        marked = outside._books_marked.get()
        db_id = outside._books_db_id.get()
        if marked is None or db_id is None:
            raise RuntimeError(
                f"{outside._REPLAY_ENV} is set: wrap the call in outside.for_books(ctx.conn) "
                "so a recorded reply cannot reach the network by mistake"
            )
        if marked:
            return _replay(plugin, owned, auth, method, url, replay_tag, db_id, replay_dir, host)
    return _send_live(plugin, owned, key_name, secret_name, auth, method, url, params, form, json_body, header,
                      token_path, host, address_key)
