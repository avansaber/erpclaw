"""One approved outside app that fails its check is left out, and the rest of ERPClaw starts.

Its folder is never imported. Books that record it do not open, and the words
name the app, what failed and the way out. An older version is imported in its
place only when these books record that very version.
"""
from __future__ import annotations

import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from approved import engine_url, install_row, loading, plant_approval, revoke
from test_tip_jar_admission import NAME as TIP_JAR, VERSION as TIP_VERSION, _fresh_process, _plant as _plant_tips, _started
from wheels import DISTRIBUTION, NAME, build_wheel, sign, trust_key

from erpclaw_books_server import app as app_mod
from erpclaw_books_server.settings import StartupRefused
from erpclaw_core import admission, backup as bk, backup_reflect, books_update, models as m, plugins, restore_upgrade
from erpclaw_core.app_signature import signature_id
from erpclaw_core.backup import BackupRefused
from erpclaw_core.manifest import Manifest
from erpclaw_core.plugins import BooksRefused

pytestmark = pytest.mark.postgres_only(reason="outside apps")

OLDER, NEWER = "1.2.0", "1.10.0"
BOX = "tip_box"
CHANGED = "its files do not match the digest its approval binds"
TAKEN = "journal"  # a bundled app with no tables of its own
CLAIMS = "it claims a bundled app name"


@pytest.fixture(autouse=True)
def _forget_the_second_app():
    yield
    for module in [n for n in sys.modules if n == BOX or n.startswith(f"{BOX}.")]:
        del sys.modules[module]


def _plant(tmp_path, private, root, version: str, *, name=NAME, distribution=DISTRIBUTION, title="Tip jar"):
    """One signed, unpacked version of a small app; returns its folder and what its approval row holds."""
    manifest = {
        "name": name, "version": version, "publisher": "Example Author", "distribution": distribution,
        "licence": "MIT",
        "source": {"repository": "https://example.com/example-author/tip-jar", "commit": f"tip-jar-{version}"},
        "engine": ">=0.0.2", "after_core_revision": "0039", "depends": {}, "conflicts": [],
        "owned_tables": [], "contracts": {}, "calls": [], "slots": {}, "voucher_types": [],
        "capabilities": {"network": [], "files": []}, "metrics": [], "plugin_contract": "plugin/6",
        "tier": "optional",
    }
    info = f"{name}-{version}.dist-info"
    members = {
        f"{name}/__init__.py": (
            "from erpclaw_core.manifest import Manifest\n"
            "from erpclaw_core.plugins import Plugin\n\n"
            f"MANIFEST = Manifest(**{manifest!r})\n"
            "PLUGIN = Plugin(manifest=MANIFEST, kind='business-module', contracts=[], slots={}, services=[], "
            f"title={title!r}, adds='Record tips.')\n").encode(),
        f"{info}/METADATA": (f"Metadata-Version: 2.1\nName: {distribution}\nVersion: {version}\n"
                             "Requires-Dist: erpclaw-core\n\n").encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
        f"{info}/entry_points.txt": f"[erpclaw.plugins]\n{name} = {name}:PLUGIN\n".encode(),
    }
    members[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in sorted(members)).encode()
    inspected = admission.inspect_wheel(build_wheel(tmp_path / f"{name}-{version}.whl", members.items()))
    digest = Manifest(**manifest).digest()
    statement, signature = sign(private, inspected.files_digest, name=name, distribution=distribution,
                                version=version, manifest_digest=digest)
    folder = admission.unpack_approved(inspected, statement, signature, approved_apps=root)
    fields = dict(distribution=distribution, name=name, version=version, manifest_digest=digest,
                  files_digest=inspected.files_digest, signature_id=signature_id(signature), approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    return folder, fields


def _approved(engine, tmp_path, monkeypatch, *versions):
    private = trust_key(monkeypatch)
    root = tmp_path / "approved"
    root.mkdir()
    planted = [_plant(tmp_path, private, root, version) for version in versions]
    for _folder, fields in planted:
        plant_approval(engine, fields)
    return private, root, planted


def _spoil(folder: Path, name: str = NAME) -> None:
    """One changed byte, and a module that says so if the folder is ever imported."""
    path = folder / name / "__init__.py"
    path.write_bytes(path.read_bytes() + b"\nraise SystemExit('a folder that failed its check was imported')\n")


def _record(engine, fields) -> None:
    with engine.begin() as conn:
        conn.execute(update(m.plugin_install).where(m.plugin_install.c.name == fields["name"]).values(
            version=fields["version"], manifest_digest=fields["manifest_digest"],
            artifact_digest=fields["files_digest"]))


def _refusal(engine) -> str:
    with pytest.raises(BooksRefused) as raised:
        plugins.check_installed(engine)
    return str(raised.value)


@pytest.mark.parametrize("status", ["installed", "disabled"])
def test_a_changed_app_is_left_out_and_its_books_do_not_open(engine, tmp_path, monkeypatch, status):
    _private, root, [(folder, fields)] = _approved(engine, tmp_path, monkeypatch, OLDER)
    _spoil(folder)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins and "sales" in registry.plugins
        assert NAME not in sys.modules
        plugins.check_installed(engine)  # books that do not record it open

        install_row(engine, fields, status=status)
        words = _refusal(engine)
    assert f"{NAME} {OLDER}" in words and CHANGED in words
    assert "put it back as it was approved" in words and "restore a backup" in words
    assert words.endswith("Nothing was changed.")


def test_the_other_approved_apps_still_load(engine, tmp_path, monkeypatch):
    private, root, [(folder, _fields)] = _approved(engine, tmp_path, monkeypatch, OLDER)
    _box_folder, box = _plant(tmp_path, private, root, OLDER, name=BOX, distribution="tip-box", title="Tip box")
    plant_approval(engine, box)
    _spoil(folder)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert BOX in registry.plugins and NAME not in registry.plugins


def test_an_older_version_these_books_record_stays(engine, tmp_path, monkeypatch):
    _private, root, [(_old, older), (folder, newer)] = _approved(engine, tmp_path, monkeypatch, OLDER, NEWER)
    _spoil(folder)
    install_row(engine, older)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == OLDER
        plugins.check_installed(engine)
        _record(engine, newer)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins
        words = _refusal(engine)
    assert f"{NAME} {NEWER}" in words and CHANGED in words
    assert "erpclaw-books-update" not in words


@pytest.mark.parametrize("failure", ["changed", "revoked"])
def test_no_older_version_stands_in_for_books_that_record_none(engine, tmp_path, monkeypatch, failure):
    private, root, [(_old, _older), (folder, newer)] = _approved(engine, tmp_path, monkeypatch, OLDER, NEWER)
    if failure == "changed":
        _spoil(folder)
    else:
        revoke(monkeypatch, private, newer["signature_id"])
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins and NAME not in sys.modules
        assert "sales" in registry.plugins


def test_a_failed_older_version_refuses_only_the_books_that_record_it(
        engine, runtime_login, tmp_path, monkeypatch):
    _private, root, [(folder, older), (_new, newer)] = _approved(engine, tmp_path, monkeypatch, OLDER, NEWER)
    _spoil(folder)
    install_row(engine, newer)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == NEWER
        plugins.check_installed(engine)

        _record(engine, older)
        words = _refusal(engine)
        assert f"{NAME} {OLDER}" in words and CHANGED in words and "erpclaw-books-update" in words

        books_update.update(engine, make_url(runtime_login).username)
        plugins.check_installed(engine)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == NAME)).mappings().one()
    assert (row["version"], row["artifact_digest"]) == (NEWER, newer["files_digest"])


@pytest.mark.parametrize("failure", ["changed", "revoked"])
def test_a_restore_goes_by_the_version_the_backup_records(engine, runtime_login, tmp_path, monkeypatch, failure):
    """Restoring is a way out: the backup records the older version, so it restores with that one while the
    newer approved version is left out."""
    private, root, [(_old, older), (folder, newer)] = _approved(engine, tmp_path, monkeypatch, OLDER, NEWER)
    if failure == "changed":
        _spoil(folder)
    else:
        revoke(monkeypatch, private, newer["signature_id"])
    install_row(engine, older)
    backup = tmp_path / "backup"
    with loading(monkeypatch, root, engine_url(engine)):
        backup_reflect.backup(engine, backup)
    target = bk.NewPostgresDatabase(engine_url(engine), f"recovered_{uuid.uuid4().hex[:8]}_test")
    try:
        with _fresh_process(monkeypatch, root):
            monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root))
            monkeypatch.setenv("ERPCLAW_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")
            restore_upgrade.restore(backup, target)
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{target.name}" WITH (FORCE)')


def test_a_new_app_is_not_checked_beside_a_failed_one(engine, tmp_path, monkeypatch):
    """The check of another app stays as strict as before: it cannot see what the failed app would add."""
    private, root, [(folder, _fields)] = _approved(engine, tmp_path, monkeypatch, OLDER)
    _spoil(folder)
    other = tmp_path / "other"
    other.mkdir()
    staged, box = _plant(tmp_path, private, other, OLDER, name=BOX, distribution="tip-box", title="Tip box")
    record = admission.AdmissionRecord(
        "tip-box", BOX, OLDER, box["files_digest"],
        admission.verify_signature((staged / admission.STATEMENT_FILE).read_bytes(),
                                   (staged / admission.SIGNATURE_FILE).read_bytes(), box["files_digest"]),
        box["signature_id"])
    (staged / admission.STATEMENT_FILE).unlink()
    (staged / admission.SIGNATURE_FILE).unlink()
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root))
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
    with pytest.raises(admission.AdmissionRefused, match=CHANGED):
        admission.candidate_request(staged, record)


def _installed_tips(engine, runtime_login, tmp_path, monkeypatch):
    """Books that hold the tip jar, its table and the runtime role's rights on it."""
    root, folder, fields, private, *_ = _plant_tips(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with _started(monkeypatch, root, engine_url(engine)):
        assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True
    return root, folder, fields, private


def _start_refusal(monkeypatch, root, runtime_login) -> str:
    with _started(monkeypatch, root, runtime_login), pytest.raises(StartupRefused) as raised:
        app_mod.prepare(for_start=True)
    return str(raised.value)


@pytest.mark.parametrize("failure", ["changed", "revoked"])
def test_a_start_names_a_left_out_app_that_owns_a_table(engine, runtime_login, tmp_path, monkeypatch, failure):
    """The table stays in the books with no policy in this process; the server says why, not only that."""
    root, folder, fields, private = _installed_tips(engine, runtime_login, tmp_path, monkeypatch)
    if failure == "changed":
        _spoil(folder, TIP_JAR)
    else:
        revoke(monkeypatch, private, fields["signature_id"])
    words = _start_refusal(monkeypatch, root, runtime_login)
    assert f"{TIP_JAR} {TIP_VERSION}" in words, words
    assert (CHANGED if failure == "changed" else "signing approval was revoked") in words
    assert "restore a backup" in words.lower() and words.endswith("Nothing was changed.")


def test_a_start_still_refuses_a_table_that_no_app_declares(engine, runtime_login, tmp_path, monkeypatch):
    root, _folder, _fields, _private = _installed_tips(engine, runtime_login, tmp_path, monkeypatch)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE stray_table (id integer)")
    words = _start_refusal(monkeypatch, root, runtime_login)
    assert "table stray_table has no runtime policy" in words, words


def _claiming(tmp_path, monkeypatch, version: str):
    """An approved outside app whose name a bundled app holds now, as books from an earlier ERPClaw would."""
    private = trust_key(monkeypatch)
    root = tmp_path / "approved"
    folder = root / "tip-box" / version
    info = f"{BOX}-{version}.dist-info"
    members = {
        f"{BOX}/__init__.py": "raise SystemExit('a folder that failed its check was imported')\n",
        f"{info}/METADATA": (f"Metadata-Version: 2.1\nName: tip-box\nVersion: {version}\n"
                             "Requires-Dist: erpclaw-core\n\n"),
        f"{info}/entry_points.txt": f"[erpclaw.plugins]\n{TAKEN} = {BOX}:PLUGIN\n",
    }
    for path, content in members.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(content)
    files = admission.files_digest(folder)
    statement, signature = sign(private, files, name=TAKEN, distribution="tip-box", version=version,
                                manifest_digest="1" * 64)
    (folder / admission.STATEMENT_FILE).write_bytes(statement)
    (folder / admission.SIGNATURE_FILE).write_bytes(signature)
    fields = dict(distribution="tip-box", name=TAKEN, version=version, manifest_digest="1" * 64, files_digest=files,
                  signature_id=signature_id(signature), approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    return root, folder, fields


def _set_record(engine, fields) -> None:
    with engine.begin() as conn:
        conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == fields["name"]))
    install_row(engine, fields)


def _recorded(engine, name: str) -> tuple:
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == name)).mappings().one()
    return row["version"], row["manifest_digest"], row["artifact_digest"]


def _own(name: str) -> dict:
    """The record of the loaded app of this name."""
    p = plugins.REGISTRY.plugins[name]
    return dict(name=name, version=p.version, manifest_digest=p.manifest.digest(), files_digest=p.artifact_digest)


@pytest.mark.parametrize("folder_state", ["kept", "gone"])
@pytest.mark.parametrize("version", ["0.0.0.1", "0.0.1"])
def test_books_of_an_app_whose_name_is_now_bundled_do_not_open_or_update(
        engine, runtime_login, tmp_path, monkeypatch, version, folder_state):
    root, folder, fields = _claiming(tmp_path, monkeypatch, version)
    plant_approval(engine, fields)
    _set_record(engine, fields)
    if folder_state == "gone":
        shutil.rmtree(folder)
    before = _recorded(engine, TAKEN)
    with _started(monkeypatch, root, engine_url(engine)) as registry:
        assert TAKEN in registry.plugins and BOX not in sys.modules
        words = _refusal(engine)
        with pytest.raises(BooksRefused) as updated:
            books_update.update(engine, make_url(runtime_login).username)
    for said in (words, str(updated.value)):
        assert f"{TAKEN} {version}" in said and CLAIMS in said, said
        assert "restore a backup" in said and "erpclaw-books-update" not in said
        assert said.endswith("Nothing was changed.")
    assert _recorded(engine, TAKEN) == before


def test_a_restore_refuses_the_record_of_an_app_whose_name_is_now_bundled(engine, tmp_path, monkeypatch):
    root, _folder, fields = _claiming(tmp_path, monkeypatch, "0.0.1")
    plant_approval(engine, fields)
    _set_record(engine, fields)
    backup = tmp_path / "backup"
    with _started(monkeypatch, root, engine_url(engine)):
        backup_reflect.backup(engine, backup)
    words = _restore_refusal(engine, monkeypatch, root, restore_upgrade.restore, backup)
    assert f"{TAKEN} 0.0.1" in words and CLAIMS in words, words


def _restore_refusal(engine, monkeypatch, root, restore, backup: Path) -> str:
    target = bk.NewPostgresDatabase(engine_url(engine), f"recovered_{uuid.uuid4().hex[:8]}_test")
    try:
        with _fresh_process(monkeypatch, root):
            monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root))
            monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
            with pytest.raises(BackupRefused) as raised:
                restore(backup, target)
        with engine.connect() as conn:
            assert not conn.exec_driver_sql("SELECT count(*) FROM pg_database WHERE datname = %(name)s",
                                            {"name": target.name}).scalar_one()
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{target.name}" WITH (FORCE)')
    return str(raised.value)


@pytest.mark.parametrize("recorded", ["the loaded version", "an earlier version"])
def test_a_bundled_apps_own_record_opens_beside_a_stale_approval_of_its_name(
        engine, runtime_login, tmp_path, monkeypatch, recorded):
    root, _folder, fields = _claiming(tmp_path, monkeypatch, "0.0.0.1")
    plant_approval(engine, fields)
    with _started(monkeypatch, root, engine_url(engine)):
        own = _own(TAKEN)
        if recorded == "an earlier version":
            own |= {"version": "0.0.0.1", "files_digest": "2" * 64}
        _set_record(engine, own)
        if recorded == "an earlier version":
            assert "Run `erpclaw-books-update`" in _refusal(engine)
            assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True
        plugins.check_installed(engine)
        assert _recorded(engine, TAKEN)[0] == plugins.REGISTRY.plugins[TAKEN].version


def test_update_backup_and_restore_name_what_failed(engine, runtime_login, tmp_path, monkeypatch):
    _private, root, [(folder, fields)] = _approved(engine, tmp_path, monkeypatch, OLDER)
    install_row(engine, fields)
    backup = tmp_path / "backup"
    with _started(monkeypatch, root, engine_url(engine)):
        backup_reflect.backup(engine, backup)
    _spoil(folder)
    with _started(monkeypatch, root, engine_url(engine)):
        with pytest.raises(BooksRefused) as updated:
            books_update.update(engine, make_url(runtime_login).username)
        with pytest.raises(BackupRefused) as backed_up:
            bk.backup(engine, tmp_path / "second")
    said = [str(updated.value), str(backed_up.value)]
    said += [_restore_refusal(engine, monkeypatch, root, restore, backup)
             for restore in (restore_upgrade.restore, bk.restore)]
    for words in said:
        assert f"{NAME} {OLDER}" in words and CHANGED in words, words
    assert not (tmp_path / "second").exists()
