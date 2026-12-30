"""The signed tip jar example joins books, runs unsigned only where allowed, and shows its number.

Each wheel is built offline with the standard library from the third tip jar
release. Each signing key is made at run time and kept only in memory; only its
public half is given to the loader. The approved folder is named directly, and
a fresh load reads the approvals these books hold before any outside code
imports.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

from approved import _cleanup_modules, engine_url, loading, plant_approval
from wheels import KEY_ID, MAKER, trust_key

from erpclaw_core import (admission, admission_child, backup as bk, backup_reflect, books_update, door, models as m,
                          plugins, restore_upgrade)
from erpclaw_core.admission import AdmissionRefused
from erpclaw_core.app_signature import SigningStatement, signature_id
from erpclaw_core.backup import BackupRefused
from erpclaw_core.common import Refusal
from erpclaw_core.db import make_engine
from erpclaw_core.manifest import build_record
from erpclaw_core.plugin_switch import _check_can_enable
from erpclaw_core.setup import create_own_books

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "outside_plugin" / "v3"
SRC = FIXTURE / "src"
PROJECT = tomllib.loads((FIXTURE / "pyproject.toml").read_text())["project"]
DISTRIBUTION = PROJECT["name"]
NAME = "tip_jar"
VERSION = PROJECT["version"]
MANIFEST_DIGEST = "bbe39bf1af650e462cec88629cb6af012b33c4fe7739e4d7954fcf91cd67693b"
SIGNED_AT = "2026-12-14T00:00:00Z"
PINNED = "This ERPClaw ran an app that is not signed, so it opens only demo books."
_WHEELS = count()


def _members() -> dict:
    files = {
        path.relative_to(SRC).as_posix(): path.read_bytes()
        for path in SRC.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
    dist_info = f"{NAME}-{VERSION}.dist-info"
    requires = "".join(f"Requires-Dist: {r}\n" for r in PROJECT["dependencies"])
    files[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {DISTRIBUTION}\nVersion: {VERSION}\n{requires}\n").encode()
    files[f"{dist_info}/WHEEL"] = b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n"
    entries = PROJECT["entry-points"]["erpclaw.plugins"]
    files[f"{dist_info}/entry_points.txt"] = (
        "[erpclaw.plugins]\n" + "".join(f"{n} = {t}\n" for n, t in entries.items())).encode()
    files[f"{dist_info}/RECORD"] = "".join(f"{p},,\n" for p in sorted(files)).encode()
    return files


def _build(path, members=None):
    if members is None:
        members = _members()
    with ZipFile(path, "w", ZIP_DEFLATED) as wheel:
        for name, content in members.items():
            wheel.writestr(name, content)
    return path


def _third_revision(upgrade: str) -> bytes:
    return (
        '"""One more revision, made for a test."""\n'
        "from alembic import op\n\n"
        "revision = 'tip_jar_0003'\n"
        "down_revision = 'tip_jar_0002'\n"
        "branch_labels = None\n"
        "depends_on = None\n"
        "creates = ()\n\n\n"
        "def upgrade() -> None:\n"
        f"{upgrade}\n\n"
        "def downgrade() -> None:\n"
        "    pass\n"
    ).encode()


def _broken_migration() -> bytes:
    return _third_revision("    op.execute('SELECT * FROM no_such_table_xyz')\n")


def _migration_that_holds_one_tip() -> bytes:
    return _third_revision(
        "    if op.get_bind().exec_driver_sql('SELECT count(*) FROM tip_jar_tip').scalar_one() > 1:\n"
        "        raise RuntimeError('more tips than this revision can move')\n")


def _variant_members(*, version=None, extra_revision=None, slot=None, unknown=False) -> dict:
    members = _members()
    if version is not None:
        old_info = f"{NAME}-{VERSION}.dist-info"
        new_info = f"{NAME}-{version}.dist-info"
        members = {(new_info + path[len(old_info):] if path.startswith(old_info) else path): content
                   for path, content in members.items()}
        members[f"{new_info}/METADATA"] = members[f"{new_info}/METADATA"].replace(
            f"Version: {VERSION}".encode(), f"Version: {version}".encode())
        init = members[f"{NAME}/__init__.py"].decode()
        init = init.replace(f'version="{VERSION}"', f'version="{version}"')
        init = init.replace(f"tip-jar-{VERSION}", f"tip-jar-{version}")
        members[f"{NAME}/__init__.py"] = init.encode()
    if extra_revision is not None:
        members[f"{NAME}/migrations/versions/tip_jar_0003_extra.py"] = extra_revision
    slot_name = "no_such_slot_xyz" if unknown else slot
    if slot_name is not None:
        init = members[f"{NAME}/__init__.py"].decode()
        assert "slots={}" in init and "MANIFEST = Manifest(" in init
        init = init.replace(
            "from erpclaw_core.manifest import Capabilities, Manifest, ServiceDecl, Source",
            "from erpclaw_core.manifest import Capabilities, Manifest, ServiceDecl, SlotDecl, Source")
        init = init.replace("MANIFEST = Manifest(",
                            "def _fill(*args):\n    return None\n\n\nMANIFEST = Manifest(", 1)
        init = init.replace(
            'slots={}, voucher_types=[VOUCHER],',
            f'slots={{"{slot_name}": SlotDecl(cardinality="one", selection="test")}}, voucher_types=[VOUCHER],')
        init = init.replace("metrics=[TIPS_TOTAL], services=[VOUCHER_NUMBERS],",
                            f'metrics=[TIPS_TOTAL], services=[VOUCHER_NUMBERS], slots={{"{slot_name}": _fill}},')
        members[f"{NAME}/__init__.py"] = init.encode()
    return members


def _digest_for(tmp_path, members) -> str:
    folder = tmp_path / f"digest-{uuid.uuid4().hex}"
    for path, content in members.items():
        if path.startswith(f"{NAME}/"):
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(folder)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", "import tip_jar\nprint(tip_jar.MANIFEST.digest())"],
        capture_output=True, text=True, cwd=tmp_path, env=env, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip().splitlines()[-1].strip()


def _sign(monkeypatch, files_digest, *, manifest_digest, version=VERSION, distribution=DISTRIBUTION, name=NAME,
          private=None):
    private = trust_key(monkeypatch, private)
    statement = SigningStatement(
        distribution=distribution, name=name, version=version, manifest_digest=manifest_digest,
        files_digest=files_digest, key_id=KEY_ID, signed_at=SIGNED_AT, maker=MAKER).canonical_bytes()
    return private, statement, private.sign(statement)


def _plant(tmp_path, monkeypatch, *, members=None, unsigned=False, manifest_digest=None):
    if members is None:
        members = _members()
        digest = MANIFEST_DIGEST if manifest_digest is None else manifest_digest
    else:
        digest = _digest_for(tmp_path, members) if manifest_digest is None else manifest_digest
    wheel = _build(tmp_path / f"tip-{next(_WHEELS)}.whl", members)
    inspected = admission.inspect_wheel(wheel)
    root = tmp_path / f"root-{uuid.uuid4().hex}"
    root.mkdir()
    if unsigned:
        folder = admission.unpack_approved(inspected, b"", b"", approved_apps=root)
        fields = dict(distribution=DISTRIBUTION, name=inspected.name, version=inspected.version,
                      manifest_digest=digest, files_digest=inspected.files_digest, signature_id="",
                      approver="Test Owner", approved_at=datetime.now(timezone.utc),
                      card_key=str(uuid.uuid4()))
        return root, folder, fields, None, b"", b"", wheel
    private, statement, signature = _sign(monkeypatch, inspected.files_digest,
                                          manifest_digest=digest, version=inspected.version)
    folder = admission.unpack_approved(inspected, statement, signature, approved_apps=root)
    fields = dict(distribution=DISTRIBUTION, name=inspected.name, version=inspected.version,
                  manifest_digest=digest, files_digest=inspected.files_digest,
                  signature_id=signature_id(signature), approver="Test Owner",
                  approved_at=datetime.now(timezone.utc), card_key=str(uuid.uuid4()))
    return root, folder, fields, private, statement, signature, wheel


def _owner(engine):
    return door.person(engine)


def _install_row(engine, name=NAME):
    with engine.connect() as conn:
        row = conn.execute(select(m.plugin_install).where(
            m.plugin_install.c.name == name)).mappings().first()
    return dict(row) if row is not None else None


def _approve(engine, action, fields, who=None):
    who = who or _owner(engine)
    card = door.act(engine, action, fields, who)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], who)
    assert posted["kind"] == "posted", posted
    return posted


def _record_tip(engine, amount="25.00"):
    posted = _approve(engine, "tip_jar_record_tip",
                      {"amount": amount, "cash_account": "Bank", "income_account": "Sales"})
    number = posted["data"]["number"]
    assert number.startswith("TIP-"), number
    return number


def _switch_on(engine, name=NAME):
    return _approve(engine, "switch_on_plugin", {"plugin": name})


def _roots(tmp_path, monkeypatch):
    staged, approved, staging = tmp_path / "staged", tmp_path / "approved", tmp_path / "staging"
    for folder in (staged, approved, staging):
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_STAGED_APPS", str(staged))
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(approved))
    return {"staged": staged, "approved": approved, "staging": staging}


def _checked(tmp_path, monkeypatch, roots, members=None, *, private=None):
    """Checks 1 and 2 over one signed wheel: the files read as data, then the app loaded in its own process."""
    version, digest = VERSION, MANIFEST_DIGEST
    if members is not None:
        digest = _digest_for(tmp_path, members)
    wheel = _build(tmp_path / f"card-{next(_WHEELS)}.whl", members)
    inspected = admission.inspect_wheel(wheel)
    version = inspected.version
    _private, statement, signature = _sign(monkeypatch, inspected.files_digest, manifest_digest=digest,
                                           version=version, private=private)
    folder, record = admission.check_signature(wheel, statement, signature,
                                               approved_apps=roots["approved"],
                                               staging_root=roots["staging"])
    card = admission.check_manifest(folder, record, timeout=120)
    return folder, record, card, statement, signature


def _stage_card(tmp_path, monkeypatch, engine, roots, backup_path, members=None, *, private=None):
    """Checks 1 to 3 over one signed wheel, then the candidate that waits for its card."""
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
    folder, record, card, statement, signature = _checked(tmp_path, monkeypatch, roots, members, private=private)
    result = _trial(monkeypatch, engine, folder, record, backup_path)
    return admission.stage_candidate(folder, record, card, statement=statement, signature=signature,
                                     staged_apps=roots["staged"], trial=result)


def _own_books(other_database):
    fresh = make_engine(other_database)
    create_own_books(fresh)
    return fresh


def _rebind(monkeypatch, registry):
    """Point every loaded core module at this load's registry, as a fresh
    process would: modules that bound the registry at import keep the
    registry of the process that loaded them."""
    for module_name, module in list(sys.modules.items()):
        if module_name.startswith("erpclaw_core") and hasattr(module, "REGISTRY"):
            monkeypatch.setattr(module, "REGISTRY", registry)


@contextmanager
def _started(monkeypatch, root, url):
    """One start on these books: the approved apps loaded, and every core module reading that registry."""
    with loading(monkeypatch, root, url) as registry, monkeypatch.context() as mp:
        _rebind(mp, registry)
        yield registry


@contextmanager
def _fresh_process(monkeypatch, folder):
    """What a new process holds before it loads: an empty registry and no app code from `folder`."""
    with monkeypatch.context() as mp:
        mp.setattr(sys, "dont_write_bytecode", False)
        mp.setattr(plugins, "_loaded", False)
        _rebind(mp, plugins.Registry())
        try:
            yield
        finally:
            _cleanup_modules(Path(folder).resolve())


def _trial(monkeypatch, engine, folder, record, backup_path, progress=None):
    """The migration trial of a checked candidate on a private copy made from the backup."""
    request = admission.candidate_request(folder, record)
    target = bk.NewPostgresDatabase(engine_url(engine), f"trial_{uuid.uuid4().hex[:8]}_test")
    with _fresh_process(monkeypatch, folder):
        admission_child.load_candidate_set(request)
        return restore_upgrade.trial(backup_path, target, candidate=record, timeout_seconds=300, progress=progress)


def _trial_copies(engine, backup_path):
    """The databases a trial of this backup made: each carries the backup's digest in its marker. Other
    databases on the server belong to other runs."""
    digest = bk._digest(json.loads((backup_path / "MANIFEST.json").read_text()))
    with engine.connect() as conn:
        return set(conn.execute(text("SELECT datname FROM pg_database WHERE strpos("
                                     "shobj_description(oid, 'pg_database'), :digest) > 0"),
                                {"digest": digest}).scalars())


@contextmanager
def _another_runs_database(engine):
    """A database that another run on the shared server makes while the trial is going."""
    name = f"erpclaw_other_{uuid.uuid4().hex[:8]}_test"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            yield
        finally:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _tip_numbers(engine):
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(text("SELECT number FROM tip_jar_tip ORDER BY number"))]


def test_signed_tip_jar_joins_books_through_the_add_card(engine, tmp_path, monkeypatch, runtime_login):
    """Checks 1 to 3 stage the candidate; approving its card records only the
    approval until the next start, when the owner update records it off."""
    roots = _roots(tmp_path, monkeypatch)
    backup_path = tmp_path / "before-adding"
    backup_reflect.backup(engine, backup_path)
    candidate_id = _stage_card(tmp_path, monkeypatch, engine, roots, backup_path)
    owner = _owner(engine)
    card = door.act(engine, "add_app", {"candidate_id": candidate_id}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _install_row(engine) is None
    assert NAME not in plugins.REGISTRY.plugins
    with engine.connect() as conn:
        approvals = conn.execute(select(m.app_approval)).mappings().all()
    assert len(approvals) == 1 and approvals[0]["name"] == NAME
    role = make_url(runtime_login).username
    with _started(monkeypatch, roots["approved"], engine_url(engine)) as registry:
        assert NAME in registry.plugins
        assert books_update.update(engine, role)["updated"] is True
        row = _install_row(engine)
        assert row is not None and row["status"] == "disabled" and row["version"] == VERSION
        _switch_on(engine)
        assert _install_row(engine)["status"] == "installed"
        assert _record_tip(engine).startswith("TIP-")
    assert NAME not in sys.modules


def test_tampered_tip_jar_is_refused_before_import(tmp_path, monkeypatch):
    """Changing one wheel file after signing fails check 1; nothing is
    imported and no candidate is kept."""
    approved, staging = tmp_path / "approved", tmp_path / "staging"
    approved.mkdir()
    staging.mkdir()
    wheel = _build(tmp_path / "signed.whl")
    inspected = admission.inspect_wheel(wheel)
    _private, statement, signature = _sign(monkeypatch, inspected.files_digest,
                                           manifest_digest=MANIFEST_DIGEST)
    members = _members()
    members[f"{NAME}/tips.py"] = members[f"{NAME}/tips.py"] + b"\n# changed\n"
    tampered = _build(tmp_path / "tampered.whl", members)
    with pytest.raises(AdmissionRefused):
        admission.check_signature(tampered, statement, signature,
                                  approved_apps=approved, staging_root=staging)
    assert NAME not in sys.modules
    assert list(staging.iterdir()) == []
    assert list(approved.iterdir()) == []


def test_unsigned_tip_jar_can_run_only_on_marked_books(engine, tmp_path, monkeypatch, other_database):
    """The unsigned wheel check is data only; the load leaves it out on books that were not
    made as demo books, a demo mark on them too, in this direct-download build and accepts
    books made as demo books, after which the same process refuses the others."""
    assert build_record().store_build is False
    root, _folder, fields, _p, _s, _sig, wheel = _plant(tmp_path, monkeypatch, unsigned=True)
    checked = admission.check_unsigned_wheel(wheel)
    assert (checked.name, checked.distribution) == (NAME, DISTRIBUTION)
    fresh = make_engine(other_database)
    create_own_books(fresh, demo=True)
    try:
        plant_approval(engine, fields)
        with loading(monkeypatch, root, engine_url(engine)) as registry:
            assert NAME not in registry.plugins and "sales" in registry.plugins
            assert plugins.unsigned_loaded() is False
        assert NAME not in sys.modules
        plant_approval(fresh, fields)
        with loading(monkeypatch, root, engine_url(fresh)) as registry:
            assert NAME in registry.plugins
            assert plugins.unsigned_loaded() is True
            with pytest.raises(door.StartRefused) as started:
                door._check_start(engine)
            assert started.value.code == "unsigned_on_real_books"
            assert str(started.value) == PINNED
    finally:
        fresh.dispose()
    assert NAME not in sys.modules


def test_failed_tip_jar_trial_leaves_the_books_open_and_keeps_the_backup(engine, tmp_path, monkeypatch):
    """A candidate migration that fails on the private copy from the backup
    drops the copy; nothing waits for a card, the backup remains and the
    original books still open."""
    roots = _roots(tmp_path, monkeypatch)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
    backup_path = tmp_path / "trial-backup"
    backup_reflect.backup(engine, backup_path)
    before = (backup_path / "MANIFEST.json").read_bytes()
    with engine.connect() as conn:
        companies = conn.execute(select(m.company.c.id)).scalars().all()
    folder, record, _card, _statement, _signature = _checked(
        tmp_path, monkeypatch, roots, _variant_members(extra_revision=_broken_migration()))
    steps, copies = [], set()

    def progress(line):
        steps.append(line)
        if line == "migrating the copy":
            copies.update(_trial_copies(engine, backup_path))

    with _another_runs_database(engine):
        with pytest.raises(BackupRefused, match="cannot be upgraded"):
            _trial(monkeypatch, engine, folder, record, backup_path, progress=progress)
        assert "migrating the copy" in steps and "checking the migrated copy" not in steps, steps
        assert copies and _trial_copies(engine, backup_path) == set()
    assert list(roots["staged"].iterdir()) == []
    assert (backup_path / "MANIFEST.json").read_bytes() == before
    with engine.connect() as conn:
        plugins.check_books(conn)
        assert conn.execute(select(m.company.c.id)).scalars().all() == companies
        assert conn.execute(select(m.app_approval)).all() == []
    assert _install_row(engine) is None


def test_failed_tip_jar_update_leaves_the_books_open_and_keeps_the_backup(
        engine, tmp_path, monkeypatch, runtime_login):
    """A release that passed its trial and was added by its card fails the
    owner update on data written since: the update rolls back whole, and the
    backup from before the card restores books that open with the previous
    release."""
    role = make_url(runtime_login).username
    roots = _roots(tmp_path, monkeypatch)
    private = trust_key(monkeypatch)
    backup_reflect.backup(engine, tmp_path / "before-adding")
    first = _stage_card(tmp_path, monkeypatch, engine, roots, tmp_path / "before-adding", private=private)
    _approve(engine, "add_app", {"candidate_id": first})
    backup_path = tmp_path / "before-update"
    with _started(monkeypatch, roots["approved"], engine_url(engine)):
        assert books_update.update(engine, role)["updated"] is True
        _switch_on(engine)
        number = _record_tip(engine)
        backup_reflect.backup(engine, backup_path)
    before = (backup_path / "MANIFEST.json").read_bytes()
    previous_root = tmp_path / "previous-approved"
    shutil.copytree(roots["approved"], previous_root)
    members = _variant_members(version="1.3.0", extra_revision=_migration_that_holds_one_tip())
    second = _stage_card(tmp_path, monkeypatch, engine, roots, backup_path, members, private=private)
    with _started(monkeypatch, roots["approved"], engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == VERSION
        _approve(engine, "add_app", {"candidate_id": second})
        later = _record_tip(engine)
    row = _install_row(engine)
    with _started(monkeypatch, roots["approved"], engine_url(engine)) as registry:
        assert registry.plugins[NAME].version == "1.3.0"
        with pytest.raises(Exception, match="more tips than this revision can move"):
            books_update.update(engine, role)
        # The data is as it was, but the newest approved release loads, so these books wait for the update.
        with engine.connect() as conn, pytest.raises(plugins.BooksRefused, match="erpclaw-books-update"):
            plugins.check_books(conn)
    assert _install_row(engine) == row and (row["version"], row["status"]) == (VERSION, "installed")
    assert _tip_numbers(engine) == [number, later]
    with _started(monkeypatch, previous_root, engine_url(engine)):
        with engine.connect() as conn:
            plugins.check_books(conn)
        listed = door.act(engine, "tip_jar_list_tips", {}, _owner(engine))
        assert listed["kind"] == "read" and number in listed["text"], listed

    # The way back: the backup from before the card holds no approval of the new release.
    assert (backup_path / "MANIFEST.json").read_bytes() == before
    target = bk.NewPostgresDatabase(engine_url(engine), f"recovered_{uuid.uuid4().hex[:8]}_test")
    try:
        with _fresh_process(monkeypatch, roots["approved"]):
            monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(roots["approved"]))
            restore_upgrade.restore(backup_path, target)
        url = make_url(engine_url(engine)).set(database=target.name).render_as_string(hide_password=False)
        recovered = make_engine(url)
        try:
            with _started(monkeypatch, roots["approved"], url) as registry:
                assert registry.plugins[NAME].version == VERSION
                with recovered.connect() as conn:
                    plugins.check_books(conn)
                assert _tip_numbers(recovered) == [number]
                assert _install_row(recovered)["version"] == VERSION
        finally:
            recovered.dispose()
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{target.name}" WITH (FORCE)')
    assert NAME not in sys.modules


def test_tip_number_shows_in_the_ledger_and_transactions(engine, tmp_path, monkeypatch, runtime_login):
    """One tip posted through its card shows the same number in the general
    ledger and the transaction list, through the number service."""
    role = make_url(runtime_login).username
    root, _folder, fields, _p, _s, _sig, _w = _plant(tmp_path, monkeypatch)
    plant_approval(engine, fields)
    with _started(monkeypatch, root, engine_url(engine)):
        assert books_update.update(engine, role)["updated"] is True
        _switch_on(engine)
        number = _record_tip(engine, "25.00")
        with engine.connect() as conn:
            income_number = conn.execute(select(m.account.c.number).where(
                m.account.c.name == "Sales")).scalar_one()
        owner = _owner(engine)
        period = {"kind": "year", "year": 2026}
        ledger = door.act(engine, "get_report",
                          {"report": "general_ledger", "account": income_number, "period": period}, owner)
        assert ledger["kind"] == "read", ledger
        tips = [ln["voucher"] for ln in ledger["data"]["lines"] if ln["voucher"].startswith("TIP-")]
        assert tips == [number], ledger["text"]
        listed = door.act(engine, "list_transactions", {"account": income_number, "period": period}, owner)
        assert listed["kind"] == "read", listed
        tips = [r["voucher"] for r in listed["data"]["rows"] if r["voucher"].startswith("TIP-")]
        assert tips == [number], listed["text"]
        assert number in listed["text"]
    assert NAME not in sys.modules


def test_tip_jar_with_an_unknown_slot_is_refused_at_the_manifest_check(tmp_path, monkeypatch):
    """Check 1 passes the wheel as data; check 2, in its own process, refuses
    the unknown slot with the loader's words."""
    approved, staging = tmp_path / "approved", tmp_path / "staging"
    approved.mkdir()
    staging.mkdir()
    members = _variant_members(unknown=True)
    wheel = _build(tmp_path / "slot.whl", members)
    inspected = admission.inspect_wheel(wheel)
    _private, statement, signature = _sign(
        monkeypatch, inspected.files_digest, manifest_digest=_digest_for(tmp_path, members))
    folder, record = admission.check_signature(wheel, statement, signature,
                                               approved_apps=approved, staging_root=staging)
    with pytest.raises(AdmissionRefused, match="unknown slot"):
        admission.check_manifest(folder, record, timeout=120)
    assert NAME not in sys.modules


def test_second_one_filler_slot_app_loads_and_switch_on_refuses_it(
        engine, tmp_path, monkeypatch, runtime_login):
    """Check 2 loads a second filler of a one-filler slot and names it; the
    switch-on checks refuse it while another enabled app fills the slot."""
    role = make_url(runtime_login).username
    members = _variant_members(slot="payment_link")
    wheel = _build(tmp_path / "filler.whl", members)
    inspected = admission.inspect_wheel(wheel)
    _private, statement, signature = _sign(
        monkeypatch, inspected.files_digest, manifest_digest=_digest_for(tmp_path, members))
    approved, staging = tmp_path / "approved", tmp_path / "staging"
    approved.mkdir()
    staging.mkdir()
    folder, record = admission.check_signature(wheel, statement, signature,
                                               approved_apps=approved, staging_root=staging)
    card = admission.check_manifest(folder, record, timeout=120)
    assert card["slots"] == ["payment_link"], card
    assert NAME not in sys.modules
    root, _folder, fields, _p, _s, _sig, _w = _plant(tmp_path, monkeypatch, members=members)
    plant_approval(engine, fields)
    with _started(monkeypatch, root, engine_url(engine)):
        assert books_update.update(engine, role)["updated"] is True
        payments = _install_row(engine, "payments")
        if payments is None or payments["status"] != "installed":
            _switch_on(engine, "payments")
        refused = door.act(engine, "switch_on_plugin", {"plugin": NAME}, _owner(engine))
        assert refused["kind"] == "refusal" and refused["code"] == "slot_already_filled", refused
        with engine.connect() as conn:
            with pytest.raises(Refusal) as raised:
                _check_can_enable(conn, NAME)
        assert raised.value.code == "slot_already_filled"
    assert NAME not in sys.modules


def test_tip_jar_passes_the_kit_with_check_nine(other_database, tmp_path):
    """The third release alone passes every kit check, including check 9 on
    its imports and table lookups."""
    env = dict(os.environ)
    env["ERPCLAW_PG_TEST_URL"] = other_database
    env["PYTHONPATH"] = str(SRC)
    env["ERPCLAW_TODAY"] = "2026-10-26"
    env["ERPCLAW_ALLOW_OWNER_RUNTIME"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "erpclaw_plugin_kit", "--path", str(SRC),
         "--object", "tip_jar:PLUGIN", "--database-url", other_database],
        capture_output=True, text=True, cwd=tmp_path, env=env, timeout=300)
    lines = [line for line in proc.stdout.splitlines() if line.startswith("check ")]
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(lines) == 9, proc.stdout
    assert all(line.endswith(": passed") for line in lines), proc.stdout
    assert any(line.startswith("check 9") for line in lines), proc.stdout
