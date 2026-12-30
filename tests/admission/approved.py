"""Plant a checked outside app folder, its approval row, and a fresh loader run.

The wheel is built from the fixtures with zipfile and signed with a key made
at run time and kept only in memory; the public half is handed to the loader
in this process through the signing trust data. A load run resets the
registry the way the loader tests do, so each run reads the books its
address names and no other run's approvals.
"""

from __future__ import annotations

import json
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import entry_points as real_entry_points
from pathlib import Path

from packaging.utils import canonicalize_name
from sqlalchemy.engine import make_url

from erpclaw_core import app_signature, demo_books, models as m, plugins
from erpclaw_core.app_signature import signature_id
from erpclaw_core.manifest import BuildRecord, build_record

from wheels import (DISTRIBUTION, KEY_ID, MANIFEST_DIGEST, NAME, VERSION, build_wheel, sign, trust_key, wheel_members)

_TOP = NAME


def _cleanup_modules(folder: Path | None) -> None:
    for mod in [n for n in sys.modules if n == _TOP or n.startswith(f"{_TOP}.")]:
        del sys.modules[mod]
    from erpclaw_core.db import metadata

    table = metadata.tables.get("tip_jar_tip")  # the fixture's one table, registered on import
    if table is not None:
        metadata.remove(table)
    if folder is not None:
        prefix = str(folder) + "/"
        sys.path[:] = [entry for entry in sys.path if entry != str(folder) and not entry.startswith(prefix)]


@contextmanager
def loading(monkeypatch, root: Path, url: str, *, store: bool = False, neighbours: bool = False):
    """One fresh first load: the registry filled from the bundled entry points
    plus the approved folders this books address approves. Yields the registry;
    the candidate's modules and every patch leave with the block. The look at
    the other databases of the server is off unless `neighbours` asks for it:
    the test server may hold books of the person who runs the tests."""
    bundled = build_record().bundled
    bundled_eps = [ep for ep in real_entry_points(group=plugins.GROUP)
                   if ep.dist is not None and ep.dist.name
                   and canonicalize_name(ep.dist.name) in bundled]
    folder = root.resolve()
    with monkeypatch.context() as mp:
        # The load turns bytecode writing off for the life of the process; each run starts as a new one does.
        mp.setattr(sys, "dont_write_bytecode", False)
        mp.setenv("ERPCLAW_APPROVED_APPS", str(folder))
        mp.setenv("ERPCLAW_DATABASE_URL", url)
        mp.setattr(plugins, "REGISTRY", plugins.Registry())
        mp.setattr(plugins, "_loaded", False)
        mp.setattr(plugins, "entry_points", lambda group: list(bundled_eps))
        mp.setattr(plugins, "_unsigned_loaded", False, raising=False)
        mp.setattr(plugins, "_verified_signatures", {}, raising=False)
        mp.setattr(plugins, "_verified_key_ids", {}, raising=False)
        mp.setattr(plugins, "_makers", {}, raising=False)
        mp.setattr(plugins, "_revoked_apps", {}, raising=False)
        mp.setattr(plugins, "_process_approvals", (), raising=False)
        mp.setattr(plugins, "_process_marked", False, raising=False)
        if not neighbours:
            mp.setattr(demo_books, "refuse_beside_real_books", lambda addresses: None)
        if store:
            record = build_record()
            mp.setattr("erpclaw_core.manifest._build_record",
                       BuildRecord(store_build=True, bundled=record.bundled))
        try:
            yield plugins.load_plugins()
        finally:
            _cleanup_modules(folder)


def assert_left_out(monkeypatch, root: Path, url: str, words: str) -> None:
    """A start on these books goes on without the app: nothing of it is imported, and what failed is kept."""
    with loading(monkeypatch, root, url) as registry:
        assert NAME not in registry.plugins and "sales" in registry.plugins
        assert NAME not in sys.modules
        assert any(app == NAME and words in kept for (app, _version), kept in plugins._failed_apps.items()), \
            plugins._failed_apps


def plant_folder(tmp_path, monkeypatch, *, mutate=None, entry_name=None, unsigned=False,
                 manifest_digest=MANIFEST_DIGEST):
    """Unpack one checked wheel under a fresh approved root and return what an
    approval row for it holds. `mutate` rewrites wheel members before signing,
    except the entry-point name, which also changes the statement's name."""
    from erpclaw_core.admission import inspect_wheel, unpack_approved

    members = wheel_members()
    if mutate is not None:
        mutate(members)
    if entry_name is not None:
        members[f"{_TOP}-{VERSION}.dist-info/entry_points.txt"] = (
            f"[erpclaw.plugins]\n{entry_name} = {_TOP}:PLUGIN\n").encode()
    wheel = build_wheel(tmp_path / f"approved-{uuid.uuid4().hex}.whl", members.items())
    private = trust_key(monkeypatch)
    root = tmp_path / f"root-{uuid.uuid4().hex}"
    root.mkdir()
    if unsigned:
        inspected = inspect_wheel(wheel)
        folder = unpack_approved(inspected, b"", b"", approved_apps=root)
        fields = dict(distribution=DISTRIBUTION, name=inspected.name, version=inspected.version,
                      manifest_digest=manifest_digest, files_digest=inspected.files_digest, signature_id="",
                      approver="Test Owner", approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
        return root, folder, fields, private, b"", b""
    if entry_name is not None:
        # A folder the wheel check itself refuses (a bundled entry name): write
        # its files and statement by hand, as a checked folder would hold them.
        folder = root / DISTRIBUTION / VERSION
        for path, content in members.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        from erpclaw_core.admission import files_digest

        digest = files_digest(folder)
        statement, signature = sign(private, digest, name=entry_name, manifest_digest=manifest_digest)
        (folder / "erpclaw-statement.json").write_bytes(statement)
        (folder / "erpclaw-signature.bin").write_bytes(signature)
        fields = dict(distribution=DISTRIBUTION, name=entry_name, version=VERSION,
                      manifest_digest=manifest_digest, files_digest=digest,
                      signature_id=signature_id(signature), approver="Test Owner",
                      approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
        return root, folder, fields, private, statement, signature
    inspected = inspect_wheel(wheel)
    statement, signature = sign(private, inspected.files_digest, manifest_digest=manifest_digest)
    folder = unpack_approved(inspected, statement, signature, approved_apps=root)
    fields = dict(distribution=DISTRIBUTION, name=inspected.name, version=inspected.version,
                  manifest_digest=manifest_digest, files_digest=inspected.files_digest,
                  signature_id=signature_id(signature), approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    return root, folder, fields, private, statement, signature


def plant_approval(engine, fields) -> None:
    """One approval row in these books, as the approval card writes it."""
    with engine.begin() as conn:
        conn.execute(m.app_approval.insert().values(**fields))


def install_row(engine, fields, *, status="installed") -> None:
    """The install record these books hold for the planted app."""
    with engine.begin() as conn:
        conn.execute(m.plugin_install.insert().values(
            name=fields["name"], version=fields["version"], kind="business-module",
            installed_at=datetime.now(timezone.utc), manifest_digest=fields["manifest_digest"],
            artifact_digest=fields["files_digest"], after_core_revision="0039", status=status))


def plant_verified(monkeypatch, name: str, signature_id_value: str, key_id: str = KEY_ID) -> None:
    """The signature and key the loader verified for this app at load, as
    `_load_approved_folder` records them beside the maker."""
    signatures = dict(getattr(plugins, "_verified_signatures", {}))
    signatures[name] = signature_id_value
    key_ids = dict(getattr(plugins, "_verified_key_ids", {}))
    key_ids[name] = key_id
    monkeypatch.setattr(plugins, "_verified_signatures", signatures, raising=False)
    monkeypatch.setattr(plugins, "_verified_key_ids", key_ids, raising=False)


def revoke_key(monkeypatch, private) -> None:
    """Trust data that revokes the signing key itself, made at run time like the key."""
    keys = {"public_keys": {KEY_ID: private.public_key().public_bytes_raw().hex()},
            "revoked_signatures": [], "revoked_keys": [KEY_ID]}
    monkeypatch.setattr(app_signature, "SIGNING_KEYS_FILE", _Keys(json.dumps(keys)))
    monkeypatch.setattr(app_signature, "_signing_keys", None)


def revoke(monkeypatch, private, signature_id_value: str) -> None:
    """Trust data that revokes one signature, made at run time like the key."""
    keys = {"public_keys": {KEY_ID: private.public_key().public_bytes_raw().hex()},
            "revoked_signatures": [signature_id_value], "revoked_keys": []}
    monkeypatch.setattr(app_signature, "SIGNING_KEYS_FILE", _Keys(json.dumps(keys)))
    monkeypatch.setattr(app_signature, "_signing_keys", None)


class _Keys:
    def __init__(self, text):
        self.text = text

    def read_text(self, *, encoding):
        return self.text


def engine_url(engine) -> str:
    return engine.url.render_as_string(hide_password=False)


def other_url(admin_url: str, name: str) -> str:
    return make_url(admin_url).set(database=name).render_as_string(hide_password=False)
