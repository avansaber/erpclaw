"""Build the outside example's wheel and sign it with an in-memory review key."""
from __future__ import annotations

import json
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "outside_plugin" / "v2"
PROJECT = tomllib.loads((FIXTURE / "pyproject.toml").read_text())["project"]
DISTRIBUTION = PROJECT["name"]
NAME = "tip_jar"
MAKER = "Renée & Co."
VERSION = PROJECT["version"]
DIST_INFO = f"{NAME}-{VERSION}.dist-info"
MANIFEST_DIGEST = "cfb777863e04e71a74f41c991167a80f7728973799b252ba4aa657e43e9e00f8"
KEY_ID = "review"
SIGNED_AT = "2026-12-14T00:00:00Z"


def wheel_members():
    files = {
        path.relative_to(FIXTURE / "src").as_posix(): path.read_bytes()
        for path in (FIXTURE / "src").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
    requires = "".join(f"Requires-Dist: {requirement}\n" for requirement in PROJECT["dependencies"])
    files[f"{DIST_INFO}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {DISTRIBUTION}\nVersion: {VERSION}\n{requires}\n"
    ).encode()
    files[f"{DIST_INFO}/WHEEL"] = (
        b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n"
    )
    entries = PROJECT["entry-points"]["erpclaw.plugins"]
    files[f"{DIST_INFO}/entry_points.txt"] = (
        "[erpclaw.plugins]\n" + "".join(f"{name} = {target}\n" for name, target in entries.items())
    ).encode()
    files[f"{DIST_INFO}/RECORD"] = "".join(f"{path},,\n" for path in sorted(files)).encode()
    return files


def build_wheel(path, members=None):
    if members is None:
        members = wheel_members().items()
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        for name, content in members:
            wheel.writestr(name, content)
    return path


class KeyResource:
    def __init__(self, text):
        self.text = text
        self.reads = 0

    def read_text(self, *, encoding):
        self.reads += 1
        if self.text is None:
            raise FileNotFoundError
        return self.text


def trust_key(monkeypatch, private=None, *, revoked_signatures=(), revoked_keys=()):
    from erpclaw_core import app_signature

    if private is None:
        private = Ed25519PrivateKey.generate()
    keys = {
        "public_keys": {KEY_ID: private.public_key().public_bytes_raw().hex()},
        "revoked_signatures": list(revoked_signatures),
        "revoked_keys": list(revoked_keys),
    }
    monkeypatch.setattr(app_signature, "SIGNING_KEYS_FILE", KeyResource(json.dumps(keys)))
    monkeypatch.setattr(app_signature, "_signing_keys", None)
    return private


def sign(private, files_digest, **overrides):
    from erpclaw_core.app_signature import SigningStatement

    fields = dict(distribution=DISTRIBUTION, name=NAME, version=VERSION, manifest_digest=MANIFEST_DIGEST,
                  files_digest=files_digest, key_id=KEY_ID, signed_at=SIGNED_AT, maker=MAKER)
    fields.update(overrides)
    statement = SigningStatement(**fields).canonical_bytes()
    return statement, private.sign(statement)


def sign_wheel(wheel, monkeypatch, *, private=None, **overrides):
    from erpclaw_core.admission import inspect_wheel

    private = trust_key(monkeypatch, private)
    return sign(private, inspect_wheel(wheel).files_digest, **overrides)


def passed_trial(record):
    """The result a passed trial of these exact files returns, for a test that does not run one."""
    from erpclaw_core.restore_upgrade import TrialResult

    return TrialResult("a" * 64, None, None, {record.name: "disabled"}, record.name, record.files_digest)
