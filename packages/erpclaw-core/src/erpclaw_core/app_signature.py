"""The signed review statement and the engine's trust data for outside apps."""
from __future__ import annotations

import hashlib
import importlib.resources
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from threading import Lock
from types import MappingProxyType
from typing import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from packaging.utils import canonicalize_name
from packaging.version import Version

from .declarations import NAME


class SignatureRefused(ValueError):
    """This engine cannot verify the app's signature."""


_SHA256 = re.compile(r"[0-9a-f]{64}")
_KEY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_UTC_SECONDS = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_MALFORMED_STATEMENT = "The app signing statement is malformed."


@dataclass(frozen=True)
class SigningStatement:
    distribution: str
    name: str
    version: str
    manifest_digest: str
    files_digest: str
    key_id: str
    signed_at: str
    maker: str

    def __post_init__(self) -> None:
        if any(type(value) is not str for value in asdict(self).values()):
            raise SignatureRefused(_MALFORMED_STATEMENT)
        if not 1 <= len(self.maker) <= 100 or any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in self.maker
        ):
            raise SignatureRefused(_MALFORMED_STATEMENT)
        try:
            if (len(self.distribution) > 200 or canonicalize_name(self.distribution, validate=True) != self.distribution
                    or not re.fullmatch(NAME, self.name) or len(self.version) > 200
                    or not _SHA256.fullmatch(self.manifest_digest) or not _SHA256.fullmatch(self.files_digest)
                    or not _KEY_ID.fullmatch(self.key_id) or not _UTC_SECONDS.fullmatch(self.signed_at)):
                raise ValueError
            if str(Version(self.version)) != self.version:
                raise ValueError
            datetime.fromisoformat(self.signed_at)
        except ValueError:
            raise SignatureRefused(_MALFORMED_STATEMENT) from None

    def canonical_bytes(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class SigningKeys:
    public_keys: Mapping[str, Ed25519PublicKey]
    revoked_signatures: frozenset[str]
    revoked_keys: frozenset[str]


SIGNING_KEYS_FILE = importlib.resources.files(__package__).joinpath("signing_keys.json")
_signing_keys: SigningKeys | str | None = None
_signing_keys_lock = Lock()


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _id_list(values: object, pattern: re.Pattern) -> frozenset[str]:
    if not isinstance(values, list) or any(not isinstance(v, str) or not pattern.fullmatch(v) for v in values):
        raise ValueError
    return frozenset(values)


def _read_signing_keys() -> SigningKeys | str:
    try:
        text = SIGNING_KEYS_FILE.read_text(encoding="utf-8")
        raw = json.loads(text, object_pairs_hook=_unique_object)
        if not isinstance(raw, dict) or set(raw) != {"public_keys", "revoked_signatures", "revoked_keys"}:
            raise ValueError
        keys = raw["public_keys"]
        if not isinstance(keys, dict) or any(
            not _KEY_ID.fullmatch(key_id) or not isinstance(key, str) or not _SHA256.fullmatch(key)
            for key_id, key in keys.items()
        ):
            raise ValueError
        public_keys = {key_id: Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)) for key_id, key in keys.items()}
        return SigningKeys(MappingProxyType(public_keys), _id_list(raw["revoked_signatures"], _SHA256),
                           _id_list(raw["revoked_keys"], _KEY_ID))
    except FileNotFoundError:
        return "The signing key file is missing. Outside apps cannot be verified."
    except OSError:
        return "The signing key file cannot be read. Outside apps cannot be verified."
    except (ValueError, RecursionError):
        return "The signing key file is malformed. Outside apps cannot be verified."


def signing_keys() -> SigningKeys:
    """Read the packaged keys once per process and keep refusals for the same lifetime."""
    global _signing_keys
    with _signing_keys_lock:
        if _signing_keys is None:
            _signing_keys = _read_signing_keys()
        if isinstance(_signing_keys, str):
            raise SignatureRefused(_signing_keys)
        return _signing_keys


def signature_id(signature: bytes) -> str:
    """The same ID is used in review records and revocation lists."""
    return hashlib.sha256(signature).hexdigest()


def verify_signature(statement: bytes, signature: bytes, files_digest: str) -> SigningStatement:
    """Verify canonical statement bytes and bind them to the caller's computed files digest."""
    try:
        if type(statement) is not bytes or len(statement) > 4096:
            raise ValueError
        signed = SigningStatement(**json.loads(statement))
        if signed.canonical_bytes() != statement:
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise SignatureRefused(_MALFORMED_STATEMENT) from None

    keys = signing_keys()
    if signed.key_id in keys.revoked_keys:
        raise SignatureRefused("The app signing key is revoked.")
    public = keys.public_keys.get(signed.key_id)
    if public is None:
        raise SignatureRefused("The app signing key is unknown.")
    if type(signature) is not bytes or len(signature) != 64:
        raise SignatureRefused("The app signature is invalid.")
    if signature_id(signature) in keys.revoked_signatures:
        raise SignatureRefused("The app signature is revoked.")
    try:
        public.verify(signature, statement)
    except InvalidSignature:
        raise SignatureRefused("The app signature is invalid.") from None
    if signed.files_digest != files_digest:
        raise SignatureRefused("The app files do not match the signing statement.")
    return signed
