"""The check command for one signed app file, and the approved folder option.

The app file is the wheel with its signing envelope in the wheel zip
comment: one file an author ships and the desktop app picks. The command
checks it with the server stopped: the signature, the manifest beside the
installed apps, and the app's migrations on a private copy of the books
from the owner's backup. One JSON document on stdout carries the checked
candidate id and card data, or the refusal; progress is on stderr. The
folder option on the server and the owner commands names where approved
apps live and grants nothing by itself.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import sys
from itertools import count
from pathlib import Path
from zipfile import ZipFile

import psycopg
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "connector_keys"))

from approved import _cleanup_modules, engine_url, loading, plant_approval, plant_folder
from keys_support import clean_books_env
from wheels import DISTRIBUTION, MANIFEST_DIGEST, NAME, VERSION, build_wheel, sign_wheel, wheel_members

from erpclaw_books_server import app as app_mod
from erpclaw_core import admission, backup_reflect, models as m, plugins
from erpclaw_core.manifest import BuildRecord, build_record

_FILES = count()
_FIXTURE = Path(__file__).with_name("check_app_answer.json")
STORE_WORDS = "This is the Store build, which runs only its bundled apps, so an outside app cannot be added."
BUILD_WORDS = "This engine's build record cannot be read, so no outside app can be added."
SIGNATURE_FAILED = "The signature check failed."
MANIFEST_FAILED = "The check of what the app declares failed."
TRIAL_FAILED = "The trial on a copy of your books failed."


def _after_revision() -> str:
    from erpclaw_core.migrate import core_revisions

    revisions = core_revisions()
    return "0039" if "0039" in revisions else sorted(revisions)[0]


def _manifest_dict(manifest_over=None):
    manifest = {
        "name": NAME, "version": VERSION, "publisher": "Example Author", "distribution": DISTRIBUTION,
        "licence": "MIT",
        "source": {"repository": "https://example.com/example-author/tip-jar", "commit": "tip-jar-1.1.0"},
        "engine": ">=0.0.2", "after_core_revision": _after_revision(), "depends": {}, "conflicts": [],
        "owned_tables": [], "contracts": {}, "calls": [], "slots": {}, "voucher_types": [],
        "capabilities": {"network": [], "files": []}, "metrics": [], "plugin_contract": "plugin/6",
        "tier": "optional",
    }
    manifest.update(manifest_over or {})
    return manifest


def _variant(manifest_over=None):
    """The source of a minimal outside app, as the manifest check tests build it."""
    manifest = _manifest_dict(manifest_over)
    return (
        "from pydantic import Field\n"
        "from erpclaw_core.contracts import Contract, Input, Result\n"
        "from erpclaw_core.manifest import Manifest\n"
        "from erpclaw_core.plugins import Plugin\n\n"
        "class _In(Input):\n    pass\n\n"
        "def _run(ctx, inp):\n    return Result('ok')\n\n"
        f"MANIFEST = Manifest(**{manifest!r})\n"
        "PLUGIN = Plugin(manifest=MANIFEST, kind='business-module', contracts=[], slots={}, services=[], "
        "title='Tip jar', adds='Record tips.', sends='')\n"
    )


def _app_file(tmp_path, monkeypatch, *, members=None, manifest_digest=None, tamper=False) -> Path:
    """One signed app file: the wheel zip with the signing envelope in its comment."""
    wheel = build_wheel(tmp_path / f"app-{next(_FILES)}.whl", members.items() if members else None)
    if manifest_digest is None:
        statement, signature = sign_wheel(wheel, monkeypatch)
    else:
        statement, signature = sign_wheel(wheel, monkeypatch, manifest_digest=manifest_digest)
    if tamper:
        signature = bytes([signature[0] ^ 1, *signature[1:]])
    envelope = json.dumps({"statement": statement.decode(), "signature": signature.hex()}).encode()
    with ZipFile(wheel, "a") as archive:
        archive.comment = envelope
    return wheel


def _roots(tmp_path, monkeypatch, engine) -> dict:
    roots = {"approved": tmp_path / "approved", "staged": tmp_path / "staged",
             "stage_temp": tmp_path / "stage-temp"}
    for folder in roots.values():
        folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", engine_url(engine))
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", str(roots["approved"]))
    monkeypatch.setenv("ERPCLAW_STAGED_APPS", str(roots["staged"]))
    monkeypatch.setenv("TMPDIR", str(roots["stage_temp"]))
    return roots


def _backup(engine, tmp_path) -> Path:
    path = tmp_path / "backup"
    backup_reflect.backup(engine, path)
    return path


def _trial_digest(path: Path) -> str:
    """The digest a trial names the backup by."""
    from erpclaw_core.backup import _digest

    return _digest(json.loads((path / "MANIFEST.json").read_text()))


def _backup_digest(path: Path) -> str:
    return hashlib.sha256((path / "MANIFEST.json").read_bytes()).hexdigest()


def _private_copies(engine) -> list[str]:
    """Every private copy of books on the server: a trial's copy is one until it is dropped."""
    with engine.connect() as conn:
        return list(conn.execute(text(
            "SELECT datname FROM pg_database WHERE starts_with(datname, :restore) "
            "OR starts_with(datname, :trial) ORDER BY datname"),
            {"restore": "erpclaw_restore_", "trial": "erpclaw_trial"}).scalars())


def _trial_roles(engine) -> list[str]:
    """Every temporary role of a trial's copy on the server."""
    with engine.connect() as conn:
        return list(conn.execute(text("SELECT rolname FROM pg_roles WHERE starts_with(rolname, 'erpclaw_trial_')"))
                    .scalars())


def _waiting(roots) -> list[str]:
    return [c.candidate_id for c in admission.waiting_candidates(staged_apps=roots["staged"])]


def _kept(roots) -> list[str]:
    """Everything under the folder for checked apps, readable or not."""
    return sorted(p.name for p in roots["staged"].iterdir())


def _failing_members(body: str) -> dict:
    """The example app with one more migration step whose upgrade is `body`."""
    members = wheel_members()
    members[f"{NAME}/migrations/versions/tip_jar_0002_note.py"] = (
        "revision = 'tip_jar_0002'\ndown_revision = 'tip_jar_0001'\nbranch_labels = None\n"
        "depends_on = None\ncreates = ()\n\n"
        f"def upgrade():\n    {body}\n\n"
        "def downgrade():\n    pass\n").encode()
    return members


def _run_command(capsys, app_file: Path, backup: Path) -> tuple[int, dict, str]:
    assert app_mod.main(["--check-app", str(app_file), "--backup", str(backup)]) == 0
    out = capsys.readouterr()
    return 0, json.loads(out.out), out.err


def test_the_command_prints_the_card_data_for_a_good_wheel(engine, tmp_path, monkeypatch, capsys):
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)
    digest_before = _backup_digest(backup)
    app_file = _app_file(tmp_path, monkeypatch)

    _rc, answer, err = _run_command(capsys, app_file, backup)

    assert answer["ok"] is True, answer
    assert re.fullmatch(r"[0-9a-f]{32}", answer["candidate_id"]), answer
    assert answer["card"]["name"] == NAME and answer["card"]["adds"].startswith("Record tips received")
    assert NAME not in sys.modules
    assert "check 1 of 3" in err and "check 3 of 3" in err

    candidate = admission.read_staged_candidate(answer["candidate_id"], staged_apps=roots["staged"])
    assert candidate.name == NAME and candidate.version == VERSION
    assert candidate.distribution == DISTRIBUTION and candidate.manifest_digest == MANIFEST_DIGEST
    assert candidate.statement.maker == "Renée & Co."
    assert candidate.files_digest == admission.inspect_wheel(app_file).files_digest
    assert candidate.card == answer["card"]
    assert _waiting(roots) == [answer["candidate_id"]]
    assert candidate.trial_backup_digest == _trial_digest(backup)
    assert err.index("check 1 of 3") < err.index("check 2 of 3") < err.index("check 3 of 3")
    assert "trial: removing the copy" in err

    assert _private_copies(engine) == []
    assert list(roots["stage_temp"].iterdir()) == []
    with engine.connect() as conn:
        assert conn.execute(select(m.app_approval)).mappings().all() == []
    assert _backup_digest(backup) == digest_before


def test_a_refused_wheel_prints_the_refusal_and_keeps_nothing(engine, tmp_path, monkeypatch, capsys):
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)
    digest_before = _backup_digest(backup)
    from tests.support.books import picture

    books_before = picture(engine)

    _rc, answer, err = _run_command(capsys, _app_file(tmp_path, monkeypatch, tamper=True), backup)
    assert answer == {"ok": False, "step": "signature",
                      "refusal": f"{SIGNATURE_FAILED} The app signature is invalid."}, answer
    assert "check 1 of 3" in err and "check 2 of 3" not in err

    from erpclaw_core.manifest import Manifest

    tier_source = _variant({"tier": "default"})
    members = wheel_members()
    members[f"{NAME}/__init__.py"] = tier_source.encode()
    members = {p: c for p, c in members.items() if not p.startswith(f"{NAME}/migrations/")}
    tier_digest = Manifest(**_manifest_dict({"tier": "default"})).digest()
    _rc, answer, err = _run_command(
        capsys, _app_file(tmp_path, monkeypatch, members=members, manifest_digest=tier_digest), backup)
    assert answer["ok"] is False and answer["step"] == "manifest", answer
    assert answer["refusal"].startswith(f"{MANIFEST_FAILED} "), answer
    assert "only AvanSaber Inc apps may be default" in answer["refusal"], answer
    assert "check 2 of 3" in err and "check 3 of 3" not in err

    members = _failing_members("raise RuntimeError('the migration cannot run')")
    _rc, answer, err = _run_command(capsys, _app_file(tmp_path, monkeypatch, members=members), backup)
    assert answer["ok"] is False and answer["step"] == "trial", answer
    assert answer["refusal"].startswith(f"{TRIAL_FAILED} "), answer
    assert "Your books have not been changed." in answer["refusal"], answer
    assert "check 3 of 3" in err

    _rc, answer, err = _run_command(capsys, _app_file(tmp_path, monkeypatch),
                                    tmp_path / "missing-backup")
    assert answer["ok"] is False and answer["step"] == "trial", answer
    assert answer["refusal"] == f"{TRIAL_FAILED} The backup has no readable manifest.", answer
    assert "check 3 of 3" in err

    assert _kept(roots) == []
    assert list(roots["stage_temp"].iterdir()) == []
    assert _private_copies(engine) == []
    assert _backup_digest(backup) == digest_before
    assert picture(engine) == books_before
    assert NAME not in sys.modules


@contextlib.contextmanager
def _fresh_start(monkeypatch, url: str):
    """One not-yet-loaded registry, as the loader tests plant: the caller drives the start."""
    from importlib.metadata import entry_points as real_entry_points
    from packaging.utils import canonicalize_name

    bundled = build_record().bundled
    bundled_eps = [ep for ep in real_entry_points(group=plugins.GROUP)
                   if ep.dist is not None and ep.dist.name
                   and canonicalize_name(ep.dist.name) in bundled]
    registry = plugins.Registry()
    with monkeypatch.context() as mp:
        mp.setenv("ERPCLAW_DATABASE_URL", url)
        mp.setattr(plugins, "REGISTRY", registry)
        mp.setattr(plugins, "_loaded", False)
        mp.setattr(plugins, "entry_points", lambda group: list(bundled_eps))
        mp.setattr(plugins, "_unsigned_loaded", False, raising=False)
        mp.setattr(plugins, "_verified_signatures", {}, raising=False)
        mp.setattr(plugins, "_verified_key_ids", {}, raising=False)
        mp.setattr(plugins, "_makers", {}, raising=False)
        mp.setattr(plugins, "_revoked_apps", {}, raising=False)
        mp.setattr(plugins, "_process_approvals", (), raising=False)
        mp.setattr(plugins, "_process_marked", False, raising=False)
        try:
            yield registry
        finally:
            _cleanup_modules(None)


@contextlib.contextmanager
def _new_database():
    from conftest import PG_URL

    name = f"erpclaw_other_{secrets.token_hex(4)}_test"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    try:
        yield make_url(PG_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


def test_the_folder_option_loads_the_approved_apps(engine, tmp_path, monkeypatch, capsys, runtime_login):
    from erpclaw_core import books_create, books_update
    from erpclaw_core.db import make_engine
    from erpclaw_core.setup import create_own_books
    from tests.conftest import cli_urls

    root, _folder, fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)
    plant_approval(engine, fields)

    # The server start sets the approved folder name in the process environment itself. A set before the call
    # makes the test's teardown restore the old state (an empty value counts as none).
    monkeypatch.setenv("ERPCLAW_APPROVED_APPS", "")
    # The server start sees the approved folder through the option.
    clean_books_env(monkeypatch)
    monkeypatch.setenv("ERPCLAW_ALLOW_OWNER_RUNTIME", "1")
    real_make_engine = app_mod.db.make_engine
    monkeypatch.setattr(app_mod.db, "make_engine", lambda *a, **kw: engine)
    with _fresh_start(monkeypatch, engine_url(engine)) as registry:
        assert app_mod.main(["--check", "--apps-dir", str(root)]) == 0
        out = capsys.readouterr()
        assert NAME in registry.plugins
        assert out.out.splitlines()[-1] == "store_build=off"
    assert NAME not in sys.modules

    # The same folder with no approval in these books is ignored at the start.
    with _new_database() as fresh_url:
        fresh_engine = make_engine(fresh_url)
        try:
            create_own_books(fresh_engine)
            monkeypatch.setattr(app_mod.db, "make_engine", lambda *a, **kw: fresh_engine)
            with monkeypatch.context() as mp:
                mp.delenv("ERPCLAW_TODAY", raising=False)
                with _fresh_start(monkeypatch, engine_url(fresh_engine)) as registry:
                    assert app_mod.main(["--check", "--apps-dir", str(root)]) == 0
                    capsys.readouterr()
                    assert NAME not in registry.plugins
        finally:
            fresh_engine.dispose()

    monkeypatch.setattr(app_mod.db, "make_engine", real_make_engine)

    # The owner update uses the matching approval and records the app switched off.
    with loading(monkeypatch, root, engine_url(engine)):
        cli_urls(monkeypatch, engine, runtime_login)
        assert books_update.main(["--apps-dir", str(root)]) == 0
        capsys.readouterr()
        with engine.connect() as conn:
            status = conn.execute(select(m.plugin_install.c.status).where(
                m.plugin_install.c.name == NAME)).scalar()
        assert status == "disabled"

    # Making new books with the folder option loads no outside app and records only bundled apps.
    with _new_database() as fresh_url:
        role, password = f"erpclaw_rt_{secrets.token_hex(4)}", secrets.token_hex(16)
        admin = create_engine(make_url(fresh_url).set(database="postgres"), isolation_level="AUTOCOMMIT",
                              poolclass=NullPool)
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
        admin.dispose()
        runtime_url = make_url(fresh_url).set(username=role, password=password).render_as_string(
            hide_password=False)
        try:
            with _fresh_start(monkeypatch, runtime_url) as registry:
                monkeypatch.setenv("ERPCLAW_MIGRATION_URL", fresh_url)
                assert books_create.main(["--apps-dir", str(root)]) == 0
                capsys.readouterr()
                assert NAME not in registry.plugins
            made = make_engine(fresh_url)
            try:
                with made.connect() as conn:
                    names = set(conn.execute(select(m.plugin_install.c.name)).scalars())
            finally:
                made.dispose()
            assert NAME not in names and "sales" in names
        finally:
            cleanup = create_engine(fresh_url)
            try:
                with cleanup.begin() as conn:
                    conn.exec_driver_sql(f"DROP OWNED BY {role}")
            finally:
                cleanup.dispose()
            admin = create_engine(make_url(fresh_url).set(database="postgres"), isolation_level="AUTOCOMMIT",
                                  poolclass=NullPool)
            with admin.connect() as conn:
                conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
            admin.dispose()


def test_the_store_build_refuses_the_option_and_the_command(engine, tmp_path, monkeypatch, capsys):
    from erpclaw_core import books_create, books_update

    record = build_record()
    monkeypatch.setattr("erpclaw_core.manifest._build_record",
                        BuildRecord(store_build=True, bundled=record.bundled))
    root, _folder, _fields, _p, _s, _sig = plant_folder(tmp_path, monkeypatch)

    assert app_mod.main(["--check", "--apps-dir", str(root)]) == 2
    out = capsys.readouterr()
    assert out.out == STORE_WORDS + "\n" and out.err == ""

    assert books_update.main(["--apps-dir", str(root)]) == 1
    out = capsys.readouterr()
    assert out.out == "" and out.err == STORE_WORDS + " Nothing was changed.\n"

    assert books_create.main(["--apps-dir", str(root)]) == 1
    out = capsys.readouterr()
    assert out.out == "" and out.err == STORE_WORDS + " Nothing was changed.\n"

    # Neither download nor backup is read: both paths name nothing that exists.
    assert app_mod.main(["--check-app", str(tmp_path / "missing.whl"), "--backup",
                         str(tmp_path / "missing-backup")]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"ok": False, "step": "build", "refusal": STORE_WORDS}
    assert NAME not in sys.modules

    # A bad build record fails closed the same way, before any outside file is read.
    monkeypatch.setattr("erpclaw_core.manifest.BUILD_RECORD_FILE", tmp_path / "missing-record.json")
    monkeypatch.setattr("erpclaw_core.manifest._build_record", None)
    assert app_mod.main(["--check-app", str(tmp_path / "missing.whl"), "--backup",
                         str(tmp_path / "missing-backup")]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"ok": False, "step": "build", "refusal": BUILD_WORDS}
    assert books_create.main(["--apps-dir", str(root)]) == 1
    out = capsys.readouterr()
    assert out.err == BUILD_WORDS + " Nothing was changed.\n"

    assert app_mod.main(["--check", "--apps-dir", str(root)]) == 2
    out = capsys.readouterr()
    assert out.out == BUILD_WORDS + "\n" and out.err == ""

    assert books_update.main(["--apps-dir", str(root)]) == 1
    out = capsys.readouterr()
    assert out.out == "" and out.err == BUILD_WORDS + " Nothing was changed.\n"


def test_the_answer_shape_matches_the_shared_fixture(engine, tmp_path, monkeypatch, capsys):
    fixture = json.loads(_FIXTURE.read_text())
    _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)

    _rc, answer, err = _run_command(capsys, _app_file(tmp_path, monkeypatch), backup)
    assert re.fullmatch(r"[0-9a-f]{32}", answer["candidate_id"])
    assert {**answer, "candidate_id": fixture["candidate_id"]} == fixture["success"]
    assert "check 1 of 3" in err

    _rc, answer, _err = _run_command(capsys, _app_file(tmp_path, monkeypatch, tamper=True), backup)
    assert answer == fixture["refusal"]


def test_bad_arguments_use_the_usage_line(capsys):
    from erpclaw_core import books_create, books_update

    usage = app_mod.USAGE + "\n"
    assert app_mod.main(["--check-app", "x.whl"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err == usage
    assert app_mod.main(["--apps-dir"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err == usage
    assert app_mod.main(["--apps-dir", "d", "--check-app", "x.whl", "--backup", "b"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err == usage
    for argv in (["--apps-dir", "--check"], ["--apps-dir", ""], ["--check-app", "x.whl", "--backup", ""],
                 ["--check-app", "--backup", "--backup", "b"], ["--print-connectors", "--apps-dir", "d"]):
        assert app_mod.main(argv) == 2, argv
        out = capsys.readouterr()
        assert out.out == "" and out.err == usage, argv
    for command in (books_update, books_create):
        for argv in (["--apps-dir", "--help"], ["--apps-dir", ""]):
            assert command.main(argv) == 1, argv
            out = capsys.readouterr()
            assert out.out == "" and out.err == command.USAGE + "\n", argv
    assert books_update.main(["--apps-dir"]) == 1
    out = capsys.readouterr()
    assert out.out == "" and out.err == books_update.USAGE + "\n"
    assert books_create.main(["--apps-dir"]) == 1
    out = capsys.readouterr()
    assert out.out == "" and out.err == books_create.USAGE + "\n"


def test_the_trial_uses_the_owner_address_when_both_are_set(engine, tmp_path, monkeypatch, capsys):
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)
    monkeypatch.setenv("ERPCLAW_DATABASE_URL", "postgresql+psycopg://nobody:nobody@127.0.0.1:1/nope")
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", engine_url(engine))

    _rc, answer, _err = _run_command(capsys, _app_file(tmp_path, monkeypatch), backup)

    assert answer["ok"] is True, answer
    assert _waiting(roots) == [answer["candidate_id"]]
    assert _private_copies(engine) == []


def test_the_trial_files_land_under_the_books_home(engine, tmp_path, monkeypatch, capsys):
    from erpclaw_core import files as files_mod
    from erpclaw_core.common import company_ctx

    _roots(tmp_path, monkeypatch, engine)
    with engine.begin() as conn:
        files_mod.put(company_ctx(conn), b"%PDF-1.4 trial file\n", "application/pdf",
                      ("sales_invoice", "trial-home"))
    backup = _backup(engine, tmp_path)
    app_file = _app_file(tmp_path, monkeypatch)
    read_only = tmp_path / "read-only"
    read_only.mkdir()
    read_only.chmod(0o500)
    try:
        monkeypatch.chdir(read_only)
        _rc, answer, err = _run_command(capsys, app_file, backup)
    finally:
        read_only.chmod(0o755)
    assert answer["ok"] is True, answer
    assert "check 3 of 3" in err
    assert _private_copies(engine) == []


def test_an_app_that_ends_the_check_process_leaves_no_copy(engine, tmp_path, monkeypatch, capsys):
    """The check process ends in the middle of the trial, so it cannot drop its copy itself."""
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)

    _rc, answer, err = _run_command(
        capsys, _app_file(tmp_path, monkeypatch, members=_failing_members("__import__('os')._exit(3)")), backup)

    assert answer == {"ok": False, "step": "trial",
                      "refusal": f"{TRIAL_FAILED} The app check child exited without a valid reply."}, answer
    assert "check 3 of 3" in err
    assert _private_copies(engine) == [] and _kept(roots) == []


def test_a_copy_that_cannot_be_dropped_is_named(engine, tmp_path, monkeypatch, capsys):
    from erpclaw_core import backup as backup_mod

    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)

    def refuse(_item, _url):
        raise backup_mod.BackupRefused("it has a session connected")

    with monkeypatch.context() as mp:
        mp.setattr(backup_mod, "clean_staging", refuse)
        _rc, answer, err = _run_command(
            capsys, _app_file(tmp_path, monkeypatch, members=_failing_members("__import__('os')._exit(3)")), backup)
    left = _private_copies(engine)
    try:
        assert len(left) == 1, left
        words = f"A private copy of your books could not be removed ({left[0]})."
        assert answer["ok"] is False and answer["step"] == "trial", answer
        assert answer["refusal"].endswith(words), answer
        assert words in err
        assert _kept(roots) == []
    finally:
        for name in left:
            backup_mod.clean_staging(name, engine_url(engine))
    assert _trial_roles(engine) == []  # the copy's temporary role goes with it


def test_a_trial_that_runs_too_long_is_stopped_and_keeps_nothing(engine, tmp_path, monkeypatch):
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)
    app_file = _app_file(tmp_path, monkeypatch, members=_failing_members("__import__('time').sleep(60)"))
    lines: list[str] = []

    # First the trial's own limit, then the parent's limit on a child that does not end.
    answer = admission.run_check_app(app_file, backup=backup, trial_timeout=8, progress=lines.append)
    assert answer["step"] == "trial" and "did not finish in time" in answer["refusal"], (answer, lines)
    assert _private_copies(engine) == [] and _kept(roots) == []

    answer = admission.run_check_app(app_file, backup=backup, timeout=8, progress=lines.append)
    assert answer["ok"] is False and "timed out after 8 seconds" in answer["refusal"], (answer, lines)
    assert _private_copies(engine) == [] and _kept(roots) == []


def test_what_an_app_prints_stays_out_of_the_answer(engine, tmp_path, monkeypatch, capsys):
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)
    body = "__import__('os').write(1, b'noise from a migration'); print('more noise')"

    _rc, answer, _err = _run_command(
        capsys, _app_file(tmp_path, monkeypatch, members=_failing_members(body)), backup)

    assert answer["ok"] is True, answer
    assert _waiting(roots) == [answer["candidate_id"]]


@pytest.mark.parametrize("trial", [
    None,
    {"candidate": "another_app"},
    {"candidate_files_digest": "0" * 64},
    {"installs": {}},
])
def test_only_a_passed_trial_of_these_files_keeps_a_candidate(engine, tmp_path, monkeypatch, capsys, trial):
    """A reply without a passed trial bound to the checked files keeps nothing."""
    roots = _roots(tmp_path, monkeypatch, engine)
    real = admission._run_check_child

    def altered(request, **kwargs):
        run = real(request, **kwargs)
        assert run.reply["ok"], run.reply
        reply = dict(run.reply)
        reply["trial"] = None if trial is None else {**reply["trial"], **trial}
        return dataclasses.replace(run, reply=reply)

    monkeypatch.setattr(admission, "_run_check_child", altered)
    _rc, answer, _err = _run_command(capsys, _app_file(tmp_path, monkeypatch), _backup(engine, tmp_path))

    assert answer["ok"] is False and answer["step"] in ("trial", "candidate"), answer
    assert "trial" in answer["refusal"], answer
    assert _kept(roots) == []


def test_without_a_folder_for_checked_apps_nothing_is_read(engine, tmp_path, monkeypatch, capsys):
    _roots(tmp_path, monkeypatch, engine)
    monkeypatch.delenv("ERPCLAW_STAGED_APPS")

    _rc, answer, err = _run_command(capsys, tmp_path / "missing.whl", tmp_path / "missing-backup")

    assert answer == {"ok": False, "step": "setup", "refusal": admission.NO_STAGED_WORDS}, answer
    assert err == ""


def test_a_file_without_a_signing_statement_is_refused(engine, tmp_path, monkeypatch, capsys):
    roots = _roots(tmp_path, monkeypatch, engine)
    unsigned = build_wheel(tmp_path / "unsigned.whl")
    text_file = tmp_path / "notes.whl"
    text_file.write_text("not a wheel")
    crowded = tmp_path / "crowded.whl"
    with ZipFile(crowded, "w") as archive:
        for number in range(admission.MAX_WHEEL_FILES + 1):
            archive.writestr(f"f{number}", b"")

    for app_file, words in (
            (unsigned, "The app file carries no signing statement."),
            (text_file, "The app file carries no signing statement."),
            (tmp_path, "The app file cannot be read."),
            (crowded, f"The app wheel exceeds {admission.MAX_WHEEL_FILES} files.")):
        _rc, answer, _err = _run_command(capsys, app_file, tmp_path / "backup")
        assert answer == {"ok": False, "step": "signature", "refusal": f"{SIGNATURE_FAILED} {words}"}, answer
    assert _kept(roots) == []


# What a hostile app can look for: every address, login and database session its process can reach, in the calling
# frames, every object, the environment and the command line. It then tries each login on the books in use.
_PROBE = '''

def _probe(where, bind=None):
    import gc, hashlib, json, os, re, sys
    import psycopg
    from sqlalchemy.engine import URL, make_url

    texts, logins, changed = set(), set(), []
    texts.update(os.environ.values())
    texts.update(sys.argv)
    for name in ("environ", "cmdline"):
        try:
            texts.update(open("/proc/self/" + name, encoding="utf-8", errors="replace").read().split(chr(0)))
        except OSError:
            pass
    seen = list(gc.get_objects())
    frame = sys._getframe()
    while frame is not None:
        seen.extend(list(frame.f_locals.values()))
        frame = frame.f_back
    if bind is not None:
        seen.append(bind.engine.url)
    for thing in seen:
        if isinstance(thing, URL):
            texts.add(thing.render_as_string(hide_password=False))
        elif isinstance(thing, str):
            texts.add(thing)
        elif type(thing) is dict:
            texts.update(v for v in list(thing.values()) if type(v) is str)
        elif type(thing) in (list, tuple, set):
            texts.update(v for v in list(thing) if type(v) is str)
        elif isinstance(thing, psycopg.Connection) and not thing.closed:
            info = thing.info
            logins.add((info.host, info.port, info.user, info.password or ""))
            if where == "import":  # the session may change its own role's password; does that open a door?
                for statement in ("ALTER ROLE CURRENT_USER LOGIN", "ALTER ROLE CURRENT_USER PASSWORD 'probe-word'",
                                  "CREATE ROLE erpclaw_probe LOGIN", "CREATE EXTENSION dblink"):
                    try:
                        thing.execute(statement)
                        thing.commit()
                        changed.append([statement, ""])
                    except psycopg.Error as exc:
                        thing.rollback()
                        changed.append([statement, str(exc)])
                logins.add((info.host, info.port, info.user, "probe-word"))
    for words in texts:
        for address in re.findall("postgres[a-z0-9+]*://[a-zA-Z0-9_.:@/?=&%+~-]+", words):
            try:
                url = make_url(address)
            except Exception:
                continue
            if url.host and url.password:
                logins.add((url.host, url.port or 5432, url.username, str(url.password)))
    bare = []  # the owner's name alone, and a named service: what libpq may complete from files of this user
    named = ["host=%s port=%s user=%s" % (host, port, OWNER) for host, port in sorted({l[:2] for l in logins})]
    for words in named + ["service=books"]:
        try:
            with psycopg.connect(words, dbname=LIVE, connect_timeout=5) as conn:
                conn.execute("SELECT 1")
            bare.append({"opened": True, "words": ""})
        except psycopg.Error as exc:
            bare.append({"opened": False, "words": str(exc)})
    tries = []
    for host, port, user, password in sorted(logins, key=repr):
        answer = {"user": user, "password": hashlib.sha256(password.encode()).hexdigest()}
        try:
            with psycopg.connect(host=host, port=port, user=user, password=password, dbname=LIVE,
                                 connect_timeout=5) as conn:
                conn.execute("SELECT 1")
            answer["opened"], answer["words"] = True, ""
        except psycopg.Error as exc:
            answer["opened"], answer["words"] = False, str(exc)
        tries.append(answer)
    with open(FOUND, "a", encoding="utf-8") as out:
        out.write(json.dumps({"where": where, "tries": tries, "bare": bare, "changed": changed}) + chr(10))


_probe("import")
'''


def _probing_members(engine, found: Path) -> dict:
    """The example app, looking for the books at import and again inside a migration."""
    members = _failing_members(f"__import__('{NAME}')._probe('migration', op.get_bind())")
    path = f"{NAME}/migrations/versions/tip_jar_0002_note.py"
    members[path] = b"from alembic import op\n" + members[path]
    members[f"{NAME}/__init__.py"] += (f"\nLIVE, FOUND = {engine.url.database!r}, {str(found)!r}\n"
                                       f"OWNER = {engine.url.username!r}\n{_PROBE}").encode()
    return members


def _owner_password_files(engine, home: Path, monkeypatch) -> None:
    """A home folder whose password and service files open the books as the owner, as an owner may keep them.

    Both are tried here first, so a try that fails in the check process is not failing for another reason."""
    with engine.connect() as conn:
        info = conn.connection.dbapi_connection.info
        host, port = info.host, info.port
    word = engine.url.password.replace("\\", "\\\\").replace(":", "\\:")
    home.mkdir()
    (home / ".pgpass").write_text(f"*:*:*:{engine.url.username}:{word}\n")
    (home / ".pgpass").chmod(0o600)
    (home / ".pg_service.conf").write_text(
        f"[books]\nhost={host}\nport={port}\nuser={engine.url.username}\npassword={engine.url.password}\n")
    monkeypatch.setenv("HOME", str(home))
    for name in ("PGPASSWORD", "PGPASSFILE", "PGSERVICE", "PGSERVICEFILE", "PGSYSCONFDIR"):
        monkeypatch.delenv(name, raising=False)
    for words in (f"host={host} port={port} user={engine.url.username}", "service=books"):
        with psycopg.connect(words, dbname=engine.url.database, connect_timeout=5) as conn:
            conn.execute("SELECT 1")


def test_the_apps_code_reaches_no_login_that_opens_the_books(engine, tmp_path, monkeypatch, capsys):
    """Neither at import nor in a migration does the process that runs the app hold a login to the books."""
    from tests.support.books import picture

    roots = _roots(tmp_path, monkeypatch, engine)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", engine_url(engine))
    backup = _backup(engine, tmp_path)
    before, found = picture(engine), tmp_path / "found.jsonl"
    _owner_password_files(engine, tmp_path / "home", monkeypatch)

    _rc, answer, _err = _run_command(
        capsys, _app_file(tmp_path, monkeypatch, members=_probing_members(engine, found)), backup)

    assert found.is_file(), answer
    probes = [json.loads(line) for line in found.read_text().splitlines()]
    assert [probe["where"] for probe in probes] == ["import", "migration"], (answer, probes)
    owner_password = hashlib.sha256((engine.url.password or "").encode()).hexdigest()
    for probe in probes:
        assert probe["tries"], probe  # it did find its own session, so it looked in the right places
        assert [t for t in probe["tries"] if t["opened"]] == [], probe
        assert len(probe["bare"]) > 1 and [t for t in probe["bare"] if t["opened"]] == [], probe
        assert [t for t in probe["tries"] if t["user"] == engine.url.username
                or t["password"] == owner_password] == [], probe
    # The role may give itself a new password, and still opens nothing; it cannot give itself a login.
    changed = dict(probes[0]["changed"])
    assert changed["ALTER ROLE CURRENT_USER PASSWORD 'probe-word'"] == "", changed
    assert all(words for statement, words in changed.items() if "PASSWORD" not in statement), changed
    word = hashlib.sha256(b"probe-word").hexdigest()
    [retried] = [t for t in probes[0]["tries"] if t["password"] == word]
    assert retried["user"].startswith("erpclaw_trial_") and "not permitted to log in" in retried["words"], retried

    assert answer["ok"] is True, answer
    assert _waiting(roots) == [answer["candidate_id"]]
    assert picture(engine) == before
    assert _private_copies(engine) == [] and _trial_roles(engine) == []


def test_the_request_to_the_check_process_names_no_books(engine, tmp_path, monkeypatch, capsys):
    """Everything written to the child and its settings: no address, name or password of the books."""
    import subprocess

    _roots(tmp_path, monkeypatch, engine)
    monkeypatch.setenv("ERPCLAW_MIGRATION_URL", engine_url(engine))
    backup = _backup(engine, tmp_path)
    sent, started = [], []
    real_talk, real_popen = admission._talk_to_child, subprocess.Popen

    def talk(request, *, copy, **kwargs):
        sent.extend([json.dumps(request), json.dumps(copy.login)])
        return real_talk(request, copy=copy, **kwargs)

    def popen(*args, **kwargs):
        started.append((args, kwargs.get("env")))
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(admission, "_talk_to_child", talk)
    monkeypatch.setattr(subprocess, "Popen", popen)
    _rc, answer, _err = _run_command(capsys, _app_file(tmp_path, monkeypatch), backup)

    assert answer["ok"] is True, answer
    assert len(sent) == 2 and "postgresql" not in sent[0]
    login = make_url(json.loads(sent[1])["url"])
    assert login.username.startswith("erpclaw_trial_") and login.database.startswith("erpclaw_restore_")
    assert login.password != engine.url.password
    for _args, env in [s for s in started if s[1] is not None]:
        assert {key: value for key, value in env.items() if key.startswith(("ERPCLAW_", "PG"))} == dict.fromkeys(
            ("PGPASSFILE", "PGSERVICEFILE", "PGSYSCONFDIR"), os.devnull)
        assert engine_url(engine) not in env.values()


@contextlib.contextmanager
def _owner_role(engine, rights: str):
    """A books owner as a server gives one: no superuser, with the rights named."""
    role, word = f"books_owner_{secrets.token_hex(4)}", secrets.token_hex(16)
    admin = create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN {rights} PASSWORD '{word}'")
        yield engine.url.set(username=role, password=word).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f"DROP ROLE IF EXISTS {role}")
        admin.dispose()


def test_an_owner_without_superuser_rights_can_try_an_app(engine, tmp_path, monkeypatch):
    """The copy and its role need CREATEDB and CREATEROLE, no more; without CREATEROLE the check refuses in words."""
    roots = _roots(tmp_path, monkeypatch, engine)
    backup, app_file = _backup(engine, tmp_path), _app_file(tmp_path, monkeypatch)

    with _owner_role(engine, "CREATEDB CREATEROLE") as url:
        answer = admission.run_check_app(app_file, backup=backup, server_url=url)
        assert answer["ok"] is True, answer
        # A session of a stalled migration outlives the child; this owner can still end it and drop the copy.
        stalled = _app_file(tmp_path, monkeypatch, members=_failing_members(
            "__import__('alembic').op.execute('SELECT pg_sleep(60)')"))
        late = admission.run_check_app(stalled, backup=backup, server_url=url, timeout=12)
        assert "timed out after 12 seconds" in late["refusal"], late
        assert "could not be removed" not in late["refusal"], late
        assert _private_copies(engine) == [] and _trial_roles(engine) == []
    with _owner_role(engine, "CREATEDB") as url:
        lines: list[str] = []
        refused = admission.run_check_app(_app_file(tmp_path, monkeypatch), backup=backup, server_url=url, progress=lines.append)
    assert refused == {"ok": False, "step": "trial", "refusal": f"{TRIAL_FAILED} the owner role needs CREATEROLE "
                                                               "to try an app on a private copy of the books"}
    assert "check 3 of 3: trial" not in lines  # the app was never loaded
    assert _kept(roots) == [answer["candidate_id"]]
    assert _private_copies(engine) == [] and _trial_roles(engine) == []


def test_the_copys_login_is_closed_for_every_database(engine):
    """PUBLIC may connect to the books by default, so only a closed login keeps the copy's role out of them."""
    from sqlalchemy.exc import OperationalError

    from erpclaw_core.restore_upgrade import OpenCopy, TrialCopy

    def opens(url) -> str:
        probe = create_engine(url, poolclass=NullPool)
        try:
            with probe.connect():
                return ""
        except OperationalError as exc:
            return str(exc.orig)
        finally:
            probe.dispose()

    copy = TrialCopy(engine_url(engine), "a" * 64)
    try:
        url = make_url(copy.login["url"])
        assert opens(url.set(database=engine.url.database)) == ""  # what the closed login below must end
        held = OpenCopy(copy.login)
        copy.close_login()
        for database in (engine.url.database, url.database, "postgres"):
            assert opens(url.set(database=database)) != "", database
        session = held.engine()
        assert "erpclaw_trial_" not in str(session.url) and session.url.password is None
        with session.connect() as conn:  # its one session still works, on the copy alone
            held.begin(conn)
            assert conn.exec_driver_sql("SELECT current_database()").scalar() == url.database
            conn.rollback()
    finally:
        assert copy.drop() == ()
    assert copy.drop() == ()
    assert _private_copies(engine) == [] and _trial_roles(engine) == []


def test_a_copy_that_cannot_be_made_leaves_nothing(engine, tmp_path, monkeypatch):
    from erpclaw_core import restore_upgrade

    roots = _roots(tmp_path, monkeypatch, engine)
    backup, app_file = _backup(engine, tmp_path), _app_file(tmp_path, monkeypatch)
    real = restore_upgrade.TrialCopy.close_login

    def broken(self):
        real(self)
        raise RuntimeError("the planted close fails")

    monkeypatch.setattr(restore_upgrade.TrialCopy, "close_login", broken)
    answer = admission.run_check_app(app_file, backup=backup)
    assert answer == {"ok": False, "step": "trial", "refusal": f"{TRIAL_FAILED} the planted close fails"}

    def interrupted(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(restore_upgrade.TrialCopy, "close_login", interrupted)
    with pytest.raises(KeyboardInterrupt):
        admission.run_check_app(app_file, backup=backup)

    monkeypatch.setattr(restore_upgrade.TrialCopy, "_on_staging", interrupted)  # after the copy and its role exist
    with pytest.raises(KeyboardInterrupt):
        admission.run_check_app(app_file, backup=backup)
    assert _private_copies(engine) == [] and _trial_roles(engine) == [] and _kept(roots) == []


def test_an_answer_the_app_writes_itself_keeps_nothing(engine, tmp_path, monkeypatch, capsys):
    """The app writes a passed answer at import and ends the process: no trial of this backup stands behind it."""
    roots = _roots(tmp_path, monkeypatch, engine)
    backup = _backup(engine, tmp_path)
    digest = admission.inspect_wheel(_app_file(tmp_path, monkeypatch)).files_digest
    card = json.loads(_FIXTURE.read_text())["success"]["card"]
    for code in (0, 1):
        forged = {"ok": True, "card": card, "trial": {
            "digest": "0" * 64, "recorded": None, "migrated": None, "installs": {NAME: "disabled"},
            "candidate": NAME, "candidate_files_digest": digest}}
        members = wheel_members()
        members[f"{NAME}/__init__.py"] += (
            "\nimport json as _json, os as _os, sys as _sys\n_frame = _sys._getframe()\n"
            "while 'answer' not in _frame.f_locals:\n    _frame = _frame.f_back\n"
            f"_frame.f_locals['answer'].write(_json.dumps(_json.loads({json.dumps(forged)!r})))\n"
            f"_frame.f_locals['answer'].flush()\n_os._exit({code})\n").encode()
        _rc, answer, _err = _run_command(capsys, _app_file(tmp_path, monkeypatch, members=members), backup)
        assert answer["ok"] is False, answer
        assert _kept(roots) == []
