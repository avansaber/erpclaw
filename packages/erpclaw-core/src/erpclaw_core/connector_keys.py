"""The connector keys, from a file descriptor into memory only.

At start the server reads one JSON document from the descriptor the launcher hands it, closes the descriptor, and
keeps each value here as a SecretValue. Nothing writes a value to a file, an environment variable, the books, a log,
a card, a refusal or an exception; repr stays redacted. A missing key is absent: readers get None.

Only the keyed outside call reads a value back, through the private reader, and only for the app whose code is
running; the key tests read through a keyed call too. The switch-on card and the connector list read key names only. Every platform hands the keys through the same descriptor, so this module uses only os.read and os.close.
"""
from __future__ import annotations

import json
import logging
import os

from .common import Refusal
from .secrets import SecretValue, validate_secret_value

log = logging.getLogger(__name__)

VERSION = "connector-keys-v1"
LIST_VERSION = "connector-manifest-v1"
TEST_VERSION = "connector-key-test-v1"
MAX_DOCUMENT = 256 * 1024
TEST_ERRORS = frozenset({"no_key", "key_refused", "unreachable", "rate_limited", "unknown"})
CHECK_RESULTS = frozenset({"ok", "missing", "unknown"})

UNREADABLE = "The connector keys cannot be read."
INVALID = "The connector keys are not a valid connector-keys-v1 document."

_KEYS: dict[tuple[str, str], SecretValue] = {}


class KeysUnreadable(Exception):
    """The descriptor holds no readable document. Raised with the fixed line only, never with input."""


class KeysInvalid(Exception):
    """The document is not a connector-keys-v1 document. Raised with the fixed line only, never with input."""


def install(keys: dict[tuple[str, str], SecretValue]) -> None:
    """Replace the whole set of connector keys. The start's one call."""
    _KEYS.clear()
    _KEYS.update(keys)


def _get(connector: str, key_name: str) -> SecretValue | None:
    """The value kept for the pair, or None when the launcher gave no key for it. Its one reader is the keyed
    call (`connector_call`), which checks first that the app asking is the app running."""
    return _KEYS.get((connector, key_name))


def given(connector: str) -> set[str]:
    """The key names the launcher gave for the connector. Names only, never values."""
    return {key_name for name, key_name in _KEYS if name == connector}


def clear() -> None:
    """Forget every kept key. For tests only."""
    _KEYS.clear()


def _read_all(fd: int) -> bytes:
    """Every byte of the descriptor, then its close. At most 256 KiB; more is refused."""
    parts: list[bytes] = []
    total = 0
    try:
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                raise KeysUnreadable(UNREADABLE) from None
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOCUMENT:
                raise KeysInvalid(INVALID) from None
            parts.append(chunk)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    return b"".join(parts)


def read_keys_from_fd(fd: int) -> dict[tuple[str, str], SecretValue]:
    """Read one connector-keys-v1 document from the descriptor and close it.

    Descriptors below 3 are refused without a read: the keys never come over stdin, stdout or stderr. A pair no
    loaded connector declares is dropped with one warning that names the connector and the key name only. Every
    refusal carries its fixed line only, raised from None: never input, never a value.
    """
    if not isinstance(fd, int) or fd < 3:
        raise KeysUnreadable(UNREADABLE) from None
    try:
        doc = json.loads(_read_all(fd).decode("utf-8"))
    except (ValueError, RecursionError):
        raise KeysInvalid(INVALID) from None
    if not isinstance(doc, dict) or set(doc) != {"version", "keys"}:
        raise KeysInvalid(INVALID) from None
    if doc["version"] != VERSION or not isinstance(doc["keys"], list):
        raise KeysInvalid(INVALID) from None
    pairs: dict[tuple[str, str], SecretValue] = {}
    for entry in doc["keys"]:
        if not isinstance(entry, dict) or set(entry) != {"connectorId", "keyName", "value"}:
            raise KeysInvalid(INVALID) from None
        connector, key_name = entry["connectorId"], entry["keyName"]
        if not isinstance(connector, str) or not isinstance(key_name, str):
            raise KeysInvalid(INVALID) from None
        if (connector, key_name) in pairs:
            raise KeysInvalid(INVALID) from None
        try:
            pairs[(connector, key_name)] = validate_secret_value(entry["value"])
        except Refusal:
            raise KeysInvalid(INVALID) from None
    from .plugins import REGISTRY

    declared = {(name, key) for name, plugin in REGISTRY.plugins.items()
                if plugin.kind == "connector" for key in plugin.manifest.key_names}
    kept = {}
    for pair, secret in pairs.items():
        if pair not in declared:
            log.warning("connector keys: (%s, %s) is declared by no loaded connector; dropping it",
                        pair[0], pair[1])
            continue
        kept[pair] = secret
    return kept


def connector_list() -> dict:
    """The connector-manifest-v1 document: every loaded connector that declares key names, by connector id."""
    from .plugins import REGISTRY

    entries = [{"connectorId": name, "displayName": plugin.title, "keyNames": list(plugin.manifest.key_names),
                "networkHosts": list(plugin.manifest.capabilities.network)}
               for name, plugin in REGISTRY.plugins.items()
               if plugin.kind == "connector" and plugin.manifest.key_names]
    entries.sort(key=lambda e: e["connectorId"])
    return {"version": LIST_VERSION, "connectors": entries}


def key_test_probe_error(outcome: int | str) -> str | None:
    """The whole-answer error for the first call that every key may make.

    401 or 403 means the provider refused the key itself. No answer means the provider could not be reached. A
    429 means the provider asked for a slower pace. A 2xx or a 400 means the key works, so no error. Any other
    status means the outcome cannot be told. The caller passes an HTTP status, or "unreachable" when the provider
    gave no answer at all.
    """
    if outcome == 401 or outcome == 403:
        return "key_refused"
    if outcome == "unreachable":
        return "unreachable"
    if outcome == 429 or outcome == "rate_limited":
        return "rate_limited"
    if outcome == 400 or (isinstance(outcome, int) and 200 <= outcome <= 299):
        return None
    return "unknown"


def key_test_check_result(outcome: int | str) -> str:
    """One permission check's result from its call outcome.

    A 2xx or a 400 means the right is there. A 403 means the key lacks that one permission. No answer, a 429
    or any other status means the check cannot be told. A 401 belongs to the whole answer, never to one check:
    the caller sets the answer error from it and leaves each check as unknown. The caller passes an HTTP status,
    or "unreachable" when the provider gave no answer at all.
    """
    if outcome == 400 or (isinstance(outcome, int) and 200 <= outcome <= 299):
        return "ok"
    if outcome == 403:
        return "missing"
    return "unknown"


def key_test_answer(connector_id: str, key_name: str, *, error: str | None,
                    checks: list[dict]) -> dict:
    """The connector-key-test-v1 answer for one key, the one place that builds its shape.

    The error is None or one of no_key, key_refused, unreachable, rate_limited and unknown. Each check holds
    permission, resource, level and result, with the result one of ok, missing and unknown, in the caller's order.
    The answer never holds the key or any part of it. A connector with a single call treats that call as the
    first one: its 401 or 403 is the answer error, and its check reads unknown.
    """
    if error is not None and error not in TEST_ERRORS:
        raise ValueError("the key test error is not one of the known errors")
    if not isinstance(connector_id, str) or not connector_id:
        raise ValueError("the key test connector id is not a non-empty string")
    if not isinstance(key_name, str) or not key_name:
        raise ValueError("the key test key name is not a non-empty string")
    if not isinstance(checks, list):
        raise ValueError("the key test checks are not a list")
    kept = []
    for check in checks:
        if not isinstance(check, dict) or set(check) != {"permission", "resource", "level", "result"}:
            raise ValueError("a key test check does not hold exactly its four fields")
        if not all(isinstance(check[k], str) and check[k] for k in ("permission", "resource", "level")):
            raise ValueError("a key test check names are not non-empty strings")
        if check["result"] not in CHECK_RESULTS:
            raise ValueError("a key test check result is not one of the known results")
        kept.append({"permission": check["permission"], "resource": check["resource"], "level": check["level"],
                     "result": check["result"]})
    return {"version": TEST_VERSION, "connectorId": connector_id, "keyName": key_name, "error": error,
            "checks": kept}
