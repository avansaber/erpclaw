"""Two approved versions of one outside app, side by side in the approved folder.

A version bump leaves the older folder and its approval standing beside the
newer ones. The newest approved version loads. A revoked older version
refuses only the books that still record it, and the owner update moves
those books to the newer version.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

from approved import engine_url, install_row, loading, plant_approval, revoke
from erpclaw_core import books_update, models as m, plugins
from erpclaw_core.admission import inspect_wheel, unpack_approved
from erpclaw_core.app_signature import signature_id
from erpclaw_core.manifest import Manifest
from erpclaw_core.plugins import BooksRefused

from wheels import DISTRIBUTION, NAME, build_wheel, sign, trust_key

OLDER, NEWER = "1.2.0", "1.10.0"


def _manifest(version: str) -> dict:
    return {
        "name": NAME, "version": version, "publisher": "Example Author", "distribution": DISTRIBUTION,
        "licence": "MIT",
        "source": {"repository": "https://example.com/example-author/tip-jar", "commit": f"tip-jar-{version}"},
        "engine": ">=0.0.2", "after_core_revision": "0039", "depends": {}, "conflicts": [],
        "owned_tables": [], "contracts": {}, "calls": [], "slots": {}, "voucher_types": [],
        "capabilities": {"network": [], "files": []}, "metrics": [], "plugin_contract": "plugin/6",
        "tier": "optional",
    }


def _plant_version(tmp_path, private, root, version: str) -> dict:
    """One signed, unpacked version of the app; returns what its approval row holds."""
    info = f"{NAME}-{version}.dist-info"
    members = {
        f"{NAME}/__init__.py": (
            "from erpclaw_core.manifest import Manifest\n"
            "from erpclaw_core.plugins import Plugin\n\n"
            f"MANIFEST = Manifest(**{_manifest(version)!r})\n"
            "PLUGIN = Plugin(manifest=MANIFEST, kind='business-module', contracts=[], slots={}, services=[], "
            "title='Tip jar', adds='Record tips.')\n").encode(),
        f"{info}/METADATA": (f"Metadata-Version: 2.1\nName: {DISTRIBUTION}\nVersion: {version}\n"
                             "Requires-Dist: erpclaw-core\n\n").encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
        f"{info}/entry_points.txt": f"[erpclaw.plugins]\n{NAME} = {NAME}:PLUGIN\n".encode(),
    }
    members[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in sorted(members)).encode()
    inspected = inspect_wheel(build_wheel(tmp_path / f"v{version}.whl", members.items()))
    digest = Manifest(**_manifest(version)).digest()
    statement, signature = sign(private, inspected.files_digest, version=version, manifest_digest=digest)
    unpack_approved(inspected, statement, signature, approved_apps=root)
    return dict(distribution=DISTRIBUTION, name=NAME, version=version, manifest_digest=digest,
                files_digest=inspected.files_digest, signature_id=signature_id(signature), approver="Test Owner",
                approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))


def _two_versions(engine, tmp_path, monkeypatch):
    private = trust_key(monkeypatch)
    root = tmp_path / "approved"
    root.mkdir()
    older = _plant_version(tmp_path, private, root, OLDER)
    newer = _plant_version(tmp_path, private, root, NEWER)
    plant_approval(engine, older)
    plant_approval(engine, newer)
    return private, root, older, newer


def _record(engine, fields) -> None:
    """Point the books' install record at this approved version."""
    with engine.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == NAME).values(
            version=fields["version"], manifest_digest=fields["manifest_digest"],
            artifact_digest=fields["files_digest"]))


def _check(engine) -> None:
    with engine.connect() as conn:
        plugins.check_books(conn)


def test_the_newest_approved_version_loads(engine, tmp_path, monkeypatch):
    _private, root, older, newer = _two_versions(engine, tmp_path, monkeypatch)
    install_row(engine, older)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == NEWER
        assert registry.plugins[NAME].artifact_digest == newer["files_digest"]
        with pytest.raises(BooksRefused, match="erpclaw-books-update"):
            _check(engine)
        _record(engine, newer)
        _check(engine)


def test_a_revoked_older_version_refuses_only_the_books_that_record_it(
        engine, runtime_login, tmp_path, monkeypatch):
    private, root, older, newer = _two_versions(engine, tmp_path, monkeypatch)
    install_row(engine, newer)
    revoke(monkeypatch, private, older["signature_id"])
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == NEWER
        _check(engine)

        _record(engine, older)
        with pytest.raises(BooksRefused) as raised:
            _check(engine)
        words = str(raised.value)
        assert f"{NAME} {OLDER}" in words and "revoked" in words
        assert "Restore a backup" in words and "erpclaw-books-update" in words

        books_update.update(engine, make_url(runtime_login).username)
        _check(engine)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == NAME)).mappings().one()
    assert (row["version"], row["artifact_digest"]) == (NEWER, newer["files_digest"])


def test_a_revoked_newer_version_leaves_the_older_one_loading(engine, tmp_path, monkeypatch):
    private, root, older, newer = _two_versions(engine, tmp_path, monkeypatch)
    install_row(engine, older)
    revoke(monkeypatch, private, newer["signature_id"])
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == OLDER
        _check(engine)
        _record(engine, newer)
        with pytest.raises(BooksRefused) as raised:
            _check(engine)
        words = str(raised.value)
        assert f"{NAME} {NEWER}" in words and "revoked" in words
        assert "erpclaw-books-update" not in words


def test_moving_the_newer_folder_away_opens_books_on_the_older_one(engine, tmp_path, monkeypatch):
    _private, root, older, _newer = _two_versions(engine, tmp_path, monkeypatch)
    install_row(engine, older)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == NEWER
        with pytest.raises(BooksRefused, match="erpclaw-books-update"):
            _check(engine)
    (root / DISTRIBUTION / NEWER).rename(tmp_path / "kept")
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == OLDER
        assert registry.plugins[NAME].artifact_digest == older["files_digest"]
        _check(engine)
