"""An approved outside app folder loads only from the exact approved files.

Each case plants a checked wheel folder and approval rows in one set of
books, then starts the loader fresh against that set of books. A folder
without its row stays out, a changed file refuses before import, and the
owner update and the restore refresh a record only under a matching row
in the books being changed.
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone

import pytest
from alembic import command
from sqlalchemy import inspect, select

from approved import (_cleanup_modules, engine_url, install_row, loading, plant_approval, plant_folder,
                    plant_verified, revoke, revoke_key)
from erpclaw_core import books_update, models as m, plugins, restore_upgrade
from erpclaw_core.app_signature import signature_id
from erpclaw_core.migrate import config as migration_config
from erpclaw_core.plugins import BooksRefused, PluginRefused
from test_plugins import plug

from wheels import DISTRIBUTION, DIST_INFO, KEY_ID, MANIFEST_DIGEST, NAME, VERSION, sign, trust_key, wheel_members


def _fake_outside(name="extra_out", *, artifact="a" * 64, tier="optional", title="Extra out"):
    p = plug(name, publisher="Example Author", distribution=f"example-{name}", tier=tier)
    p.artifact_digest = artifact
    p.title = title
    return p


def _plant_fake(monkeypatch, p):
    monkeypatch.setitem(plugins.REGISTRY.plugins, p.name, p)
    monkeypatch.setattr(plugins.REGISTRY, "order", plugins.REGISTRY.order + [p.name])
    return p


def _approval_fields(p, *, signature_id_value="b" * 64):
    return dict(distribution=f"example-{p.name}", name=p.name, version=p.version,
                manifest_digest=p.manifest.digest(), files_digest=p.artifact_digest,
                signature_id=signature_id_value, approver="Test Owner",
                approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))


def test_an_approved_folder_loads_after_its_check(engine, tmp_path, monkeypatch):
    """The approved app loads; revoked, it stays out while bundled apps load,
    and books recording it refuse with its name and the way out."""
    root, folder, fields, private, _statement, _signature = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME in registry.plugins
        assert registry.plugins[NAME].artifact_digest == fields["files_digest"]
        assert "sales" in registry.plugins
    assert NAME not in sys.modules

    install_row(engine, fields)
    revoke(monkeypatch, private, fields["signature_id"])
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins
        assert "sales" in registry.plugins
        with engine.connect() as conn:
            with pytest.raises(BooksRefused) as raised:
                plugins.check_books(conn)
    words = str(raised.value)
    assert NAME in words and "revoked" in words and "Restore a backup" in words


def test_a_byte_changed_after_approval_is_refused_before_import(engine, tmp_path, monkeypatch):
    """One changed byte breaks the files digest; the refusal names the app and
    its module never enters sys.modules."""
    root, folder, fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    (folder / NAME / "tips.py").write_bytes((folder / NAME / "tips.py").read_bytes() + b"\n")
    with pytest.raises(PluginRefused, match=NAME):
        with loading(monkeypatch, root, engine_url(engine)):
            pass
    assert NAME not in sys.modules


def test_a_folder_without_its_row_never_loads(engine, tmp_path, monkeypatch, other_database):
    """The same valid folder loads for the books holding its row and stays out
    for books with no row: one books address supplies the approvals."""
    root, _folder, fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    url = engine_url(engine)
    with loading(monkeypatch, root, url) as registry:
        assert NAME in registry.plugins
    # The other books hold no approval table rows for this app.
    with loading(monkeypatch, root, other_database) as registry:
        assert NAME not in registry.plugins
        assert "sales" in registry.plugins


def test_a_file_in_a_second_package_changes_the_digest(engine, tmp_path, monkeypatch):
    """A file added beside the approved package changes the whole-folder
    digest, and the app is refused before import."""
    from erpclaw_core.admission import files_digest

    root, folder, fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    before = files_digest(folder)
    extra = folder / "second_pkg"
    extra.mkdir()
    (extra / "__init__.py").write_bytes(b"")
    assert files_digest(folder) != before
    with pytest.raises(PluginRefused, match=NAME):
        with loading(monkeypatch, root, engine_url(engine)):
            pass
    assert NAME not in sys.modules


def test_a_folder_with_a_bundled_name_or_our_publisher_is_refused_before_import(
        engine, tmp_path, monkeypatch, other_database):
    """Both claims refuse before import: the entry point stays unloaded."""
    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch, entry_name="sales")
    plant_approval(engine, fields)
    with pytest.raises(PluginRefused, match="sales"):
        with loading(monkeypatch, root, engine_url(engine)):
            pass
    assert NAME not in sys.modules

    def our_publisher(members):
        key = f"{NAME}/__init__.py"
        members[key] = members[key].replace(b'publisher="Example Author"', b'publisher="AvanSaber Inc"')

    root, _folder, fields, _p, _s, _sig = plant_folder(
        tmp_path, monkeypatch, mutate=our_publisher, manifest_digest="0" * 64)
    from erpclaw_core.db import make_engine
    from erpclaw_core.setup import create_own_books

    fresh = make_engine(other_database)
    try:
        create_own_books(fresh)
        plant_approval(fresh, fields)
        with pytest.raises(PluginRefused, match=NAME):
            with loading(monkeypatch, root, engine_url(fresh)):
                pass
    finally:
        fresh.dispose()
    assert NAME not in sys.modules


def test_the_update_refuses_changed_outside_files_without_a_new_approval(
        engine, runtime_login, monkeypatch, tmp_path):
    """Changed outside files need a fresh approval in these books for the exact
    files; without one the update refuses before any write, naming the app. An
    approval whose signature id was never the verified one stands for nothing."""
    from sqlalchemy.engine import make_url

    _root, _folder, real_fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    p = _plant_fake(monkeypatch, _fake_outside(artifact="a" * 64))
    plant_verified(monkeypatch, p.name, real_fields["signature_id"])
    with engine.begin() as conn:
        plugins.install_into(conn, p)
    p.artifact_digest = "c" * 64
    role = make_url(runtime_login).username
    with pytest.raises(BooksRefused, match="extra_out"):
        books_update.update(engine, role)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "a" * 64

    plant_approval(engine, _approval_fields(p))  # a signature id nobody verified
    with pytest.raises(BooksRefused, match="extra_out"):
        books_update.update(engine, role)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "a" * 64

    with engine.begin() as conn:
        conn.execute(m.app_approval.delete())
    plant_approval(engine, _approval_fields(p, signature_id_value=real_fields["signature_id"]))
    assert books_update.update(engine, role)["updated"] is True
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "c" * 64


def test_the_update_records_an_outside_app_only_with_its_approval(
        engine, runtime_login, monkeypatch, tmp_path):
    """The missing-record path records the app switched off only under a
    matching approval in these books, bound to the verified signature."""
    from sqlalchemy.engine import make_url

    _root, _folder, real_fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    p = _plant_fake(monkeypatch, _fake_outside(artifact="d" * 64))
    plant_verified(monkeypatch, p.name, real_fields["signature_id"])
    role = make_url(runtime_login).username
    books_update.update(engine, role)
    with engine.connect() as conn:
        assert conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == "extra_out")).first() is None
    plant_approval(engine, _approval_fields(p))  # a signature id nobody verified
    books_update.update(engine, role)
    with engine.connect() as conn:
        assert conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == "extra_out")).first() is None
    with engine.begin() as conn:
        conn.execute(m.app_approval.delete())
    plant_approval(engine, _approval_fields(p, signature_id_value=real_fields["signature_id"]))
    books_update.update(engine, role)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["status"] == "disabled" and row["artifact_digest"] == "d" * 64


def test_restore_refreshes_an_outside_app_only_with_a_matching_approval(engine, tmp_path, monkeypatch):
    """The backup carries the approval row; the refresh and the missing-app
    record match the restored books' own rows, never another books' rows."""
    import json

    from erpclaw_core import backup_reflect

    _root, _folder, real_fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    p = _plant_fake(monkeypatch, _fake_outside(artifact="e" * 64))
    plant_verified(monkeypatch, p.name, real_fields["signature_id"])
    with engine.begin() as conn:
        plugins.install_into(conn, p)
    p.artifact_digest = "f" * 64
    with pytest.raises(Exception, match="extra_out"):
        with engine.begin() as conn:
            restore_upgrade._refresh_install_records(conn)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "e" * 64

    plant_approval(engine, _approval_fields(p))  # a signature id nobody verified
    with pytest.raises(Exception, match="extra_out"):
        with engine.begin() as conn:
            restore_upgrade._refresh_install_records(conn)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "e" * 64

    with engine.begin() as conn:
        conn.execute(m.app_approval.delete())
    plant_approval(engine, _approval_fields(p, signature_id_value=real_fields["signature_id"]))
    backup = tmp_path / "backup"
    backup_reflect.backup(engine, backup)
    _manifest, files = restore_upgrade.read(backup)
    restored = [json.loads(line) for line in files["app_approval"]]
    assert restored and restored[0]["name"] == "extra_out" and restored[0]["files_digest"] == "f" * 64

    with engine.begin() as conn:
        restore_upgrade._refresh_install_records(conn)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "f" * 64

    with engine.begin() as conn:
        conn.execute(m.plugin_install.delete().where(m.plugin_install.c.name == "extra_out"))
    with engine.begin() as conn:
        assert "extra_out" in restore_upgrade._missing_branches(conn)
        restore_upgrade._install_missing(conn, ["extra_out"])
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["status"] == "disabled"


def test_new_books_record_no_outside_app(engine, tmp_path, monkeypatch, other_database):
    """A fresh process for fresh books loads and records no outside app, even
    with an approved folder on disk for another set of books."""
    from erpclaw_core import setup as setup_mod
    from erpclaw_core.db import make_engine

    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root))
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", other_database)
    monkeypatch.setattr(plugins, "REGISTRY", plugins.Registry())
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "_unsigned_loaded", False, raising=False)
    monkeypatch.setattr(plugins, "_makers", {}, raising=False)
    monkeypatch.setattr(plugins, "_revoked_apps", {}, raising=False)
    monkeypatch.setattr(plugins, "_process_approvals", (), raising=False)
    monkeypatch.setattr(plugins, "_process_marked", False, raising=False)
    fresh = make_engine(other_database)
    try:
        assert NAME not in plugins.load_plugins().plugins
        setup_mod.create_own_books(fresh)
        with fresh.connect() as conn:
            assert conn.execute(select(m.plugin_install).where(
                m.plugin_install.c.name == NAME)).first() is None
    finally:
        fresh.dispose()
        for mod in [n for n in sys.modules if n == NAME or n.startswith(f"{NAME}.")]:
            del sys.modules[mod]


def test_a_switch_on_card_made_before_a_file_change_is_superseded(engine, monkeypatch):
    """The card token binds the recorded code digest: refreshing the record to
    newly approved files ends the old card with the fresh-card words."""
    from erpclaw_core import approvals

    p = _plant_fake(monkeypatch, _fake_outside(name="tip_jar_out", artifact="1" * 64, title="Tip jar out"))
    with engine.begin() as conn:
        plugins.record_disabled(conn, p)
    card = approvals.propose(engine, plugins.REGISTRY.contracts["switch_on_plugin"], {"plugin": "tip_jar_out"})
    assert card.status == "card", (card.status, card.text)
    p.artifact_digest = "2" * 64  # the newly approved files, loaded and recorded
    with engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "tip_jar_out")
                     .values(artifact_digest="2" * 64))
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status != "committed"
    with engine.connect() as conn:
        old = conn.execute(select(m.approval).where(m.approval.c.id == card.approval_id)).mappings().one()
    assert old["status"] == "superseded"
    assert "Something changed since that card was made, so nothing was saved." in (old["decision_json"] or "")
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == "tip_jar_out")).mappings().one()
    assert row["status"] == "disabled"


def test_books_at_the_previous_revision_update_and_open(engine):
    """Books without the approval table read as having no approvals, and the
    migration up brings the table with an app switched off still recorded."""
    from erpclaw_core.admission import read_approvals

    with engine.begin() as conn:
        command.downgrade(migration_config(conn), "core@0049")
    with engine.connect() as conn:
        assert read_approvals(conn) == ()
        assert not inspect(conn).has_table("app_approval")
    with engine.begin() as conn:
        from erpclaw_core.migrate import upgrade

        upgrade(conn)
    with engine.connect() as conn:
        assert inspect(conn).has_table("app_approval")
        assert read_approvals(conn) == ()
        plugins.check_books(conn)


def test_the_downgrade_refuses_while_an_approval_stands(engine, runtime_login):
    """A standing approval row refuses the downgrade and survives it; the empty
    table downgrades. The runtime role may SELECT and INSERT only."""
    from sqlalchemy import text as sa_text
    from sqlalchemy.engine import make_url

    fields = dict(distribution="tip-jar", name=NAME, version="1.1.0", manifest_digest=MANIFEST_DIGEST,
                  files_digest="a" * 64, signature_id="b" * 64, approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    plant_approval(engine, fields)
    with engine.begin() as conn:
        with pytest.raises(RuntimeError, match="app_approval"):
            command.downgrade(migration_config(conn), "core@0049")
    with engine.connect() as conn:
        assert conn.execute(select(m.app_approval)).mappings().one()["name"] == NAME
    with engine.begin() as conn:
        conn.execute(m.app_approval.delete())
        command.downgrade(migration_config(conn), "core@0049")
    with engine.connect() as conn:
        assert not inspect(conn).has_table("app_approval")
    with engine.begin() as conn:
        from erpclaw_core.migrate import upgrade

        upgrade(conn)
    role = make_url(runtime_login).username
    with engine.begin() as conn:
        from erpclaw_core.grants import apply_grants

        apply_grants(conn, role)
        held = {priv: conn.execute(sa_text("SELECT has_table_privilege(:r, 'app_approval', :p)"),
                                   {"r": role, "p": priv}).scalar_one()
                for priv in ("SELECT", "INSERT", "UPDATE", "DELETE")}
    assert held == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False}


def test_a_key_revoked_approved_app_is_skipped_and_its_books_refuse(engine, tmp_path, monkeypatch):
    """Revoking the signing key keeps the app out at load, bundled apps still
    load, and books recording it refuse with its name and the way out."""
    root, _folder, fields, private, _statement, _signature = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    install_row(engine, fields)
    revoke_key(monkeypatch, private)
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME not in registry.plugins
        assert "sales" in registry.plugins
        with engine.connect() as conn:
            with pytest.raises(BooksRefused) as raised:
                plugins.check_books(conn)
    words = str(raised.value)
    assert NAME in words and "revoked" in words and "Restore a backup" in words


def test_an_approval_whose_key_is_now_revoked_no_longer_stands(engine, runtime_login, monkeypatch, tmp_path):
    """A matching approval bound to the verified signature still refuses when
    its signing key has since been revoked: the update and the restore
    refresh both refuse, naming the app, with records unchanged."""
    from sqlalchemy.engine import make_url

    _root, _folder, real_fields, private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    p = _plant_fake(monkeypatch, _fake_outside(artifact="a" * 64))
    plant_verified(monkeypatch, p.name, real_fields["signature_id"])
    with engine.begin() as conn:
        plugins.install_into(conn, p)
    p.artifact_digest = "c" * 64
    plant_approval(engine, _approval_fields(p, signature_id_value=real_fields["signature_id"]))
    revoke_key(monkeypatch, private)
    role = make_url(runtime_login).username
    with pytest.raises(BooksRefused, match="extra_out"):
        books_update.update(engine, role)
    with engine.begin() as conn:
        with pytest.raises(Exception, match="extra_out"):
            restore_upgrade._refresh_install_records(conn)
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(m.plugin_install.c.name == "extra_out")).mappings().one()
    assert row["artifact_digest"] == "a" * 64


def test_a_folder_claiming_our_publisher_in_another_spelling_is_refused_before_import(
        engine, tmp_path, monkeypatch):
    """Every spelling of our publisher refuses before import: the unpacked
    dict, the joined words, a named value, the imported publisher name, and a
    harmless first manifest ahead of the real one. The module never loads."""
    key = f"{NAME}/__init__.py"
    plain = b'publisher="Example Author"'
    ours = b'publisher="AvanSaber Inc"'

    def unpacked(members):
        members[key] = members[key].replace(plain, b'**{"publisher": "AvanSaber Inc"}')

    def joined(members):
        members[key] = members[key].replace(plain, b'publisher="AvanSaber " + "Inc"')

    def named(members):
        members[key] = b'_PUBLISHER_NAME = "AvanSaber Inc"\n\n\n' + members[key].replace(
            plain, b"publisher=_PUBLISHER_NAME")

    def imported(members):
        members[key] = members[key].replace(
            b"from erpclaw_core.manifest import Capabilities, Manifest, Source",
            b"from erpclaw_core.manifest import Capabilities, Manifest, PUBLISHER, Source").replace(
            plain, b"publisher=PUBLISHER")

    def decoy(members):
        members[key] = b'_DECOY = Manifest(publisher="Example Author")\n\n\n' + members[key].replace(
            plain, ours)

    # Loaded by hand, not through `loading`: its cleanup would remove the
    # module either way and could not show whether the refusal came first.
    from importlib.metadata import entry_points as real_entry_points

    from packaging.utils import canonicalize_name

    from erpclaw_core.manifest import build_record

    bundled_eps = [ep for ep in real_entry_points(group=plugins.GROUP)
                   if ep.dist is not None and ep.dist.name
                   and canonicalize_name(ep.dist.name) in build_record().bundled]
    for mutate in (unpacked, joined, named, imported, decoy):
        root, _folder, fields, _p, _s, _sig = plant_folder(
            tmp_path, monkeypatch, mutate=mutate, manifest_digest="0" * 64)
        plant_approval(engine, fields)
        monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root.resolve()))
        monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
        monkeypatch.setattr(plugins, "REGISTRY", plugins.Registry())
        monkeypatch.setattr(plugins, "_loaded", False)
        monkeypatch.setattr(plugins, "entry_points", lambda group: list(bundled_eps))
        monkeypatch.setattr(plugins, "_unsigned_loaded", False, raising=False)
        monkeypatch.setattr(plugins, "_verified_signatures", {}, raising=False)
        monkeypatch.setattr(plugins, "_verified_key_ids", {}, raising=False)
        monkeypatch.setattr(plugins, "_makers", {}, raising=False)
        monkeypatch.setattr(plugins, "_revoked_apps", {}, raising=False)
        monkeypatch.setattr(plugins, "_process_approvals", (), raising=False)
        monkeypatch.setattr(plugins, "_process_marked", False, raising=False)
        with pytest.raises(PluginRefused, match=NAME):
            plugins.load_plugins()
        assert NAME not in sys.modules
        with engine.begin() as conn:
            conn.execute(m.app_approval.delete())
        _cleanup_modules(root.resolve())


def test_a_folder_claiming_a_bundled_distribution_is_refused_before_import(engine, tmp_path, monkeypatch):
    """An approved folder whose distribution is bundled refuses before import,
    even though its files and statement match its approval row."""
    from erpclaw_core.admission import files_digest

    bundled = "erpclaw-sales"
    members = wheel_members()
    for path in [p for p in members if p.startswith(f"{DIST_INFO}/")]:
        members[path.replace(DIST_INFO, "erpclaw_sales-1.1.0.dist-info", 1)] = members.pop(path)
    meta = "erpclaw_sales-1.1.0.dist-info/METADATA"
    members[meta] = members[meta].replace(f"Name: {DISTRIBUTION}".encode(), f"Name: {bundled}".encode())
    private = trust_key(monkeypatch)
    root = tmp_path / f"root-{uuid.uuid4().hex}"
    folder = root / bundled / VERSION
    for path, content in members.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    digest = files_digest(folder)
    statement, signature = sign(private, digest, distribution=bundled)
    (folder / "erpclaw-statement.json").write_bytes(statement)
    (folder / "erpclaw-signature.bin").write_bytes(signature)
    plant_approval(engine, dict(distribution=bundled, name=NAME, version=VERSION,
                                manifest_digest=MANIFEST_DIGEST, files_digest=digest,
                                signature_id=signature_id(signature), approver="Test Owner",
                                approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4())))
    with pytest.raises(PluginRefused, match=NAME):
        with loading(monkeypatch, root, engine_url(engine)):
            pass
    assert NAME not in sys.modules


def test_a_fresh_approval_for_changed_files_appends(engine):
    """A second approval for the same distribution, name and version but new
    files stands beside the first: the update path can be given its fresh row."""
    fields = dict(distribution="tip-jar", name=NAME, version="1.1.0", manifest_digest=MANIFEST_DIGEST,
                  files_digest="a" * 64, signature_id="b" * 64, approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    plant_approval(engine, fields)
    plant_approval(engine, {**fields, "manifest_digest": "d" * 64, "files_digest": "e" * 64,
                            "signature_id": "f" * 64, "card_key": str(uuid.uuid4())})
    with engine.connect() as conn:
        rows = conn.execute(select(m.app_approval)).mappings().all()
    assert {r["files_digest"] for r in rows} == {"a" * 64, "e" * 64}


def test_a_company_first_books_record_no_outside_app(tmp_path, monkeypatch, other_database):
    """The company-first path on fresh books loads and records no outside app,
    with an approved folder on disk for another set of books."""
    from erpclaw_core import setup as setup_mod
    from erpclaw_core.db import make_engine

    root, _folder, _fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(root))
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", other_database)
    monkeypatch.setattr(plugins, "REGISTRY", plugins.Registry())
    monkeypatch.setattr(plugins, "_loaded", False)
    monkeypatch.setattr(plugins, "_unsigned_loaded", False, raising=False)
    monkeypatch.setattr(plugins, "_verified_signatures", {}, raising=False)
    monkeypatch.setattr(plugins, "_verified_key_ids", {}, raising=False)
    monkeypatch.setattr(plugins, "_makers", {}, raising=False)
    monkeypatch.setattr(plugins, "_revoked_apps", {}, raising=False)
    monkeypatch.setattr(plugins, "_process_approvals", (), raising=False)
    monkeypatch.setattr(plugins, "_process_marked", False, raising=False)
    fresh = make_engine(other_database)
    try:
        setup_mod.create_company(fresh, "Fresh Co")
        assert NAME not in plugins.REGISTRY.plugins
        with fresh.connect() as conn:
            assert conn.execute(select(m.plugin_install).where(
                m.plugin_install.c.name == NAME)).first() is None
    finally:
        fresh.dispose()
        for mod in [n for n in sys.modules if n == NAME or n.startswith(f"{NAME}.")]:
            del sys.modules[mod]


def _restore_target(engine):
    from erpclaw_core.backup import NewPostgresDatabase

    return NewPostgresDatabase(engine.url.render_as_string(hide_password=False),
                               f"restored_{uuid.uuid4().hex[:8]}_test")


def _admin(engine):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    return create_engine(make_url(engine.url).set(database="postgres").render_as_string(hide_password=False),
                         poolclass=NullPool)


def _database_exists(engine, name) -> bool:
    admin = _admin(engine)
    try:
        with admin.connect() as conn:
            return name in list(conn.exec_driver_sql(
                "SELECT datname FROM pg_database").scalars())
    finally:
        admin.dispose()


def _drop_database(engine, name) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    admin = create_engine(make_url(engine.url).set(database="postgres").render_as_string(hide_password=False),
                          isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        admin.dispose()


def test_restore_uses_the_backups_own_approvals_not_the_live_books(engine, tmp_path, monkeypatch):
    """End to end: an approval planted in the live books after the backup was
    taken does not refresh the restored record, and an approval the backup
    carries refreshes it after the live row is gone."""
    from erpclaw_core import backup_reflect
    from erpclaw_core.backup import BackupRefused
    from erpclaw_core.db import make_engine
    from sqlalchemy.engine import make_url

    _root, _folder, real_fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    p = _plant_fake(monkeypatch, _fake_outside(artifact="e" * 64))
    plant_verified(monkeypatch, p.name, real_fields["signature_id"])
    with engine.begin() as conn:
        plugins.install_into(conn, p)
    p.artifact_digest = "f" * 64
    approval_fields = _approval_fields(p, signature_id_value=real_fields["signature_id"])
    target_without = _restore_target(engine)
    target_with = _restore_target(engine)
    try:
        without = tmp_path / "without"
        backup_reflect.backup(engine, without)
        plant_approval(engine, approval_fields)  # the live books only, after the backup
        with pytest.raises(BackupRefused, match="extra_out"):
            restore_upgrade.restore(without, target_without)
        assert not _database_exists(engine, target_without.name)

        with_backup = tmp_path / "with"
        backup_reflect.backup(engine, with_backup)
        with engine.begin() as conn:
            conn.execute(m.app_approval.delete())  # gone from the live books now
        result = restore_upgrade.restore(with_backup, target_with)
        assert result.location == target_with.name
        restored = make_engine(make_url(engine.url).set(database=target_with.name).render_as_string(
            hide_password=False))
        try:
            with restored.connect() as conn:
                row = conn.execute(select(m.plugin_install).where(
                    m.plugin_install.c.name == "extra_out")).mappings().one()
                approvals = conn.execute(select(m.app_approval)).mappings().all()
        finally:
            restored.dispose()
        assert row["artifact_digest"] == "f" * 64
        assert [a["signature_id"] for a in approvals] == [real_fields["signature_id"]]
    finally:
        _drop_database(engine, target_without.name)
        _drop_database(engine, target_with.name)


def test_restore_refuses_a_recorded_app_the_backup_does_not_approve(engine, tmp_path, monkeypatch):
    """The record already matches the loaded files, and this process loaded the
    app under the live books' approval: without its own matching approval the
    backup is refused before anything is staged or migrated."""
    from erpclaw_core import backup_reflect
    from erpclaw_core.backup import BackupRefused

    _root, _folder, real_fields, _private, _s, _sig = plant_folder(tmp_path, monkeypatch)
    p = _plant_fake(monkeypatch, _fake_outside(artifact="e" * 64))
    plant_verified(monkeypatch, p.name, real_fields["signature_id"])
    with engine.begin() as conn:
        plugins.install_into(conn, p)
    matching = _approval_fields(p, signature_id_value=real_fields["signature_id"])
    other_files = {**matching, "files_digest": "a" * 64}
    stages = []
    monkeypatch.setattr(restore_upgrade, "_hook", lambda step, **_: stages.append(step))
    targets = []
    try:
        for label, approval in (("none", None), ("other-files", other_files),
                                ("unverified", {**matching, "signature_id": "b" * 64})):
            with engine.begin() as conn:
                conn.execute(m.app_approval.delete())
            if approval is not None:
                plant_approval(engine, approval)
            backup_reflect.backup(engine, tmp_path / label)
            with engine.begin() as conn:
                conn.execute(m.app_approval.delete())
            plant_approval(engine, matching)  # the live books approve it; the backup does not
            targets.append(_restore_target(engine))
            with pytest.raises(BackupRefused, match="extra_out"):
                restore_upgrade.restore(tmp_path / label, targets[-1])
            assert not _database_exists(engine, targets[-1].name)
            assert stages == []

        backup_reflect.backup(engine, tmp_path / "approved")
        targets.append(_restore_target(engine))
        assert restore_upgrade.restore(tmp_path / "approved", targets[-1]).location == targets[-1].name
    finally:
        for target in targets:
            _drop_database(engine, target.name)


def test_an_updated_app_with_migrations_starts_again(engine, runtime_login, tmp_path, monkeypatch):
    """The owner update and the switch-on read the app's branch from the approved folder; no bytecode is written
    there, so the next start still finds the files the approval binds."""
    from sqlalchemy.engine import make_url

    root, folder, fields, *_ = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with loading(monkeypatch, root, engine_url(engine)):
        assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True
        with engine.begin() as conn:
            plugins.enable_plugin(conn, NAME)
        assert sys.dont_write_bytecode is True
    assert list(folder.rglob("__pycache__")) == []
    with loading(monkeypatch, root, engine_url(engine)) as registry:
        assert NAME in registry.plugins
        with engine.connect() as conn:
            plugins.check_books(conn)
