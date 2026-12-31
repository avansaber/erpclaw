"""Trying a candidate app's migrations on a private copy of the books.

The copy is staged at the backup's recorded revisions, proven against the backup there, migrated to this
installation's head with the candidate recorded switched off, and checked. It is then dropped: nothing is
published, the backup stays for another try, and the books in use are never opened by the trial.
"""
from __future__ import annotations

import _thread
import contextlib
import signal
import threading
import time

import pytest
from sqlalchemy import Column, String, Table, text

from backup_support import databases, nothing_published, pg_new, snapshot  # noqa: F401  (a fixture)
from erpclaw_core import backup as bk, backup_reflect as br, models as m, restore_upgrade as ru
from erpclaw_core.admission import AdmissionRecord
from erpclaw_core.app_signature import SigningStatement
from erpclaw_core.db import READ, make_engine, metadata
from erpclaw_core.migrate import applied_revisions, core_head, upgrade_plugin
from erpclaw_core.plugins import REGISTRY, _branch_ids, record_disabled
from test_plugins import plug

GOOD = '''"""extra base"""
from alembic import op
import sqlalchemy as sa

revision = 'extra_0001'
down_revision = None
branch_labels = ('extra',)
depends_on = None
creates = ('extra_thing',)


def upgrade() -> None:
    op.create_table('extra_thing', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    raise NotImplementedError
'''

FAILING = '''"""extra base, failing after it starts"""
from alembic import op
import sqlalchemy as sa

revision = 'extra_0001'
down_revision = None
branch_labels = ('extra',)
depends_on = None
creates = ('extra_thing',)


def upgrade() -> None:
    op.create_table('extra_thing', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))
    raise RuntimeError("the planted migration fails")


def downgrade() -> None:
    raise NotImplementedError
'''

STALLING = '''"""extra base, stalling after it starts"""
import time

from alembic import op
import sqlalchemy as sa

revision = 'extra_0001'
down_revision = None
branch_labels = ('extra',)
depends_on = None
creates = ('extra_thing',)


def upgrade() -> None:
    op.create_table('extra_thing', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))
    time.sleep(30)


def downgrade() -> None:
    raise NotImplementedError
'''

MAKER = "An Outside Maker"


@contextlib.contextmanager
def candidate(tmp_path, script: str, monkeypatch, **manifest):
    """The loaded set plus one candidate app, as a caller that has loaded it leaves it."""
    branch = tmp_path / "extra_branch"
    branch.mkdir()
    (branch / "extra_0001.py").write_text(script)
    table = Table("extra_thing", metadata, Column("id", String(36), primary_key=True),
                  info={"owner": "extra", "runtime": READ})
    p = plug("extra", owned_tables=["extra_thing"], migrations=branch, after_core_revision="0004", **manifest)
    monkeypatch.setitem(REGISTRY.plugins, "extra", p)
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + ["extra"])
    _branch_ids.cache_clear()
    try:
        yield p
    finally:
        metadata.remove(table)
        _branch_ids.cache_clear()


def record_of(p) -> AdmissionRecord:
    """The signing record that names exactly this loaded app."""
    statement = SigningStatement(
        distribution=p.manifest.distribution, name=p.name, version=p.version, manifest_digest=p.manifest.digest(),
        files_digest=p.artifact_digest, key_id="review", signed_at="2026-12-14T00:00:00Z", maker=MAKER)
    return AdmissionRecord(p.manifest.distribution, p.name, p.version, p.artifact_digest, statement, "b" * 64)


def run_trial(tmp_path, target, p, **options):
    options.setdefault("timeout_seconds", 120)
    return ru.trial(tmp_path / "b", target, candidate=record_of(p), **options)


def _seen(monkeypatch):
    """The revisions proven and the install records after the checks, as the trial saw them."""
    seen = {}

    def hook(step, conn=None, **kw):
        if conn is None:
            return
        if step == "proved":
            seen["proved"] = applied_revisions(conn)
        if step == "checked":
            seen["installs"] = {r["name"]: dict(r) for r in
                                conn.execute(text("SELECT * FROM plugin_install")).mappings()}

    monkeypatch.setattr(ru, "_HOOK", hook)
    return seen


def test_a_good_branch_passes_and_the_copy_is_dropped(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    seen = _seen(monkeypatch)
    with candidate(tmp_path, GOOD, monkeypatch) as p:
        target = pg_new()
        result = run_trial(tmp_path, target, p)
    # Proven at the backup's recorded revisions, then everything at head, the candidate switched off.
    assert seen["proved"] == {result.recorded.core, *result.recorded.plugins.values()}
    assert result.recorded.core == core_head()
    assert result.migrated.core == core_head()
    _, chains = br.chains()
    for name, rev in result.migrated.plugins.items():
        assert rev == chains[name][0], name
    assert result.migrated.plugins["extra"] == "extra_0001"
    assert result.installs["extra"] == "disabled"
    assert seen["installs"]["extra"]["status"] == "disabled"
    assert seen["installs"]["sales"]["status"] == "installed"
    # The copy, the final database and any file root are gone when the call returns.
    nothing_published(target)


def test_a_failing_migration_leaves_the_books_and_drops_the_copy(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    before = snapshot(engine)
    with candidate(tmp_path, FAILING, monkeypatch) as p:
        target = pg_new()
        with pytest.raises(bk.BackupRefused) as refusal:
            run_trial(tmp_path, target, p)
    assert "cannot be upgraded" in str(refusal.value)
    second = make_engine(engine.url.render_as_string(hide_password=False))
    try:
        assert bk.book_diff(engine, second) == []
    finally:
        second.dispose()
    assert snapshot(engine) == before
    assert (tmp_path / "b" / "MANIFEST.json").is_file()  # the backup remains for another try
    nothing_published(target)


def test_an_outside_candidate_is_tried_before_any_approval(engine, tmp_path, pg_new, monkeypatch):
    """The trial runs before the owner's card, so an app of another publisher has no approval yet; its
    migration still runs on the copy, and a failing one refuses."""
    br.backup(engine, tmp_path / "b")
    with candidate(tmp_path, GOOD, monkeypatch, publisher=MAKER) as p:
        result = run_trial(tmp_path, pg_new(), p)
    assert result.migrated.plugins["extra"] == "extra_0001"
    assert result.installs["extra"] == "disabled"


def test_an_outside_candidates_failing_migration_refuses(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    with candidate(tmp_path, FAILING, monkeypatch, publisher=MAKER) as p:
        with pytest.raises(bk.BackupRefused, match="cannot be upgraded"):
            run_trial(tmp_path, pg_new(), p)


def test_a_new_version_of_a_recorded_outside_app_is_tried(engine, tmp_path, pg_new, monkeypatch):
    """The books record older files of the app, and the new files hold no approval yet: the trial checks
    them on the copy, while a restore of the same backup still refuses them."""
    with candidate(tmp_path, GOOD, monkeypatch, publisher=MAKER) as p:
        with engine.begin() as conn:
            upgrade_plugin(conn, "extra")
            record_disabled(conn, p)
            conn.execute(text("UPDATE plugin_install SET artifact_digest = :old WHERE name = 'extra'"),
                         {"old": "1" * 64})
        br.backup(engine, tmp_path / "b")
        result = run_trial(tmp_path, pg_new(), p)
        assert result.installs["extra"] == "disabled"
        target = pg_new()
        with pytest.raises(bk.BackupRefused, match="no matching approval"):
            ru.restore(tmp_path / "b", target)
        nothing_published(target)


def test_the_time_limit_drops_the_copy(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    before = snapshot(engine)
    with candidate(tmp_path, STALLING, monkeypatch) as p:
        target = pg_new()
        started = time.monotonic()
        with pytest.raises(bk.BackupRefused) as refusal:
            run_trial(tmp_path, target, p, timeout_seconds=2)
        elapsed = time.monotonic() - started
    assert "did not finish in time" in str(refusal.value)
    assert elapsed < 20  # the stalled migration sleeps far longer; the limit stopped it
    assert snapshot(engine) == before
    nothing_published(target)


def test_each_step_is_reported(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    lines: list[str] = []
    with candidate(tmp_path, GOOD, monkeypatch) as p:
        run_trial(tmp_path, pg_new(), p, progress=lines.append)

    def at(words: str) -> int:
        return next(i for i, line in enumerate(lines) if words in line)

    assert at("staging a private copy") < at("loading the backup")
    assert at("loading the backup") < at("proving the copy")
    assert at("proving the copy") < at("migrating the copy")
    assert at("migrating the copy") < at("checking the migrated copy")
    assert at("checking the migrated copy") < at("removing the copy")
    assert "removing the copy" in lines[-1]


def test_the_trial_never_writes_over_a_database(engine, tmp_path, pg_new, monkeypatch):
    """The shared stage refuses a database name that already exists, before anything is staged."""
    br.backup(engine, tmp_path / "b")
    before = snapshot(engine)
    target = bk.NewPostgresDatabase(engine.url.render_as_string(hide_password=False), engine.url.database)
    staged = []
    monkeypatch.setattr(bk, "_HOOK", lambda step, **kw: staged.append(step))
    with pytest.raises(bk.BackupRefused) as refusal:
        bk._PostgresStage(target, "0" * 64)
    assert str(refusal.value) == f"database {target.name} already exists; restore never writes over anything"
    assert staged == []  # the refusal comes from the initial guard, before a staging database is made
    assert databases(target.name) == [target.name]
    assert databases("erpclaw\\_restore\\_%") == []
    assert snapshot(engine) == before


def test_a_mail_sender_candidate_is_tried_too(engine, tmp_path, pg_new, monkeypatch):
    """An update leaves our own mail sender unrecorded; a trial of one still runs its branch. The manifest check
    refuses another publisher's mail sender, so no trial sees one."""
    br.backup(engine, tmp_path / "b")
    sender = {"slots": {"send_message": lambda *args: None}}
    with candidate(tmp_path, FAILING, monkeypatch, **sender) as p:
        target = pg_new()
        with pytest.raises(bk.BackupRefused, match="cannot be upgraded"):
            run_trial(tmp_path, target, p)
        nothing_published(target)


@pytest.mark.parametrize("script", [GOOD, FAILING], ids=["passes", "fails"])
def test_books_with_no_install_rows_still_try_the_candidate(engine, tmp_path, pg_new, monkeypatch, script):
    with engine.begin() as conn:
        conn.execute(m.plugin_install.delete())
    br.backup(engine, tmp_path / "b")
    with candidate(tmp_path, script, monkeypatch, publisher=MAKER) as p:
        target = pg_new()
        if script is FAILING:
            with pytest.raises(bk.BackupRefused, match="cannot be upgraded"):
                run_trial(tmp_path, target, p)
        else:
            result = run_trial(tmp_path, target, p)
            assert result.migrated.plugins["extra"] == "extra_0001"
            assert result.installs == {"extra": "disabled"}
            assert (result.candidate, result.candidate_files_digest) == ("extra", p.artifact_digest)
        nothing_published(target)


def test_a_recorded_apps_first_branch_runs(engine, tmp_path, pg_new, monkeypatch):
    """The books record the app from before it had tables; the new version's branch is what is tried."""
    with candidate(tmp_path, FAILING, monkeypatch, publisher=MAKER) as p:
        branch, p.migrations = p.migrations, None
        with engine.begin() as conn:
            record_disabled(conn, p)
        br.backup(engine, tmp_path / "b")
        p.migrations = branch
        with pytest.raises(bk.BackupRefused, match="cannot be upgraded"):
            run_trial(tmp_path, pg_new(), p)


def test_an_app_that_is_not_the_one_signed_is_not_tried(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    with candidate(tmp_path, GOOD, monkeypatch) as p:
        record = record_of(p)
        p.artifact_digest = "c" * 64
        target = pg_new()
        with pytest.raises(bk.BackupRefused, match="nothing was tried"):
            ru.trial(tmp_path / "b", target, candidate=record)
        nothing_published(target)


def test_an_interrupt_drops_the_copy(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    release = threading.Event()

    def hook(step, **kw):
        if step == "migrating":
            _thread.interrupt_main()
            release.wait(30)

    monkeypatch.setattr(ru, "_HOOK", hook)
    # a process that ignores Ctrl-C would not raise: the test sets Python's own handler, and puts the old one back
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with candidate(tmp_path, GOOD, monkeypatch) as p:
            target = pg_new()
            try:
                with pytest.raises(KeyboardInterrupt):
                    run_trial(tmp_path, target, p)
                nothing_published(target)
            finally:
                release.set()
    finally:
        signal.signal(signal.SIGINT, before)


def test_a_progress_error_drops_the_copy(engine, tmp_path, pg_new, monkeypatch):
    """The reader of the lines has gone: every later line fails too, and the copy is still dropped."""
    br.backup(engine, tmp_path / "b")
    broken: list[str] = []

    def progress(line: str) -> None:
        if broken or "checking the migrated copy" in line:
            broken.append(line)
            raise BrokenPipeError

    with candidate(tmp_path, GOOD, monkeypatch) as p:
        target = pg_new()
        with pytest.raises(BrokenPipeError):
            run_trial(tmp_path, target, p, progress=progress)
        assert "removing the copy" in broken
        nothing_published(target)


def test_a_copy_that_cannot_be_dropped_is_named(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")

    class Kept(bk._PostgresStage):
        def cleanup(self):
            return self.name

    def progress(line: str) -> None:
        if "checking the migrated copy" in line:
            raise BrokenPipeError

    monkeypatch.setattr(ru, "_PostgresStage", Kept)
    with candidate(tmp_path, GOOD, monkeypatch) as p:
        for options in ({"progress": progress}, {}):
            with pytest.raises(bk.BackupRefused, match="staging left for an administrator: erpclaw_restore_"):
                run_trial(tmp_path, pg_new(), p, **options)


def _slow_stage(monkeypatch, arrive: threading.Event, wait: float):
    """A copy that is made on the server at once and handed over only after `wait`, or when told."""

    class Slow(bk._PostgresStage):
        def __init__(self, *args):
            super().__init__(*args)
            arrive.wait(wait)

    monkeypatch.setattr(ru, "_PostgresStage", Slow)


def test_a_copy_made_after_the_limit_is_dropped(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    _slow_stage(monkeypatch, threading.Event(), 4)
    with candidate(tmp_path, GOOD, monkeypatch) as p:
        target = pg_new()
        with pytest.raises(bk.BackupRefused, match="did not finish in time"):
            run_trial(tmp_path, target, p, timeout_seconds=1)
        nothing_published(target)


def test_a_copy_still_being_made_is_reported_and_dropped_by_its_maker(engine, tmp_path, pg_new, monkeypatch):
    br.backup(engine, tmp_path / "b")
    arrive = threading.Event()
    _slow_stage(monkeypatch, arrive, 60)
    monkeypatch.setattr(ru, "_UNWIND_S", 0.1)
    monkeypatch.setattr(ru, "_STAGING_S", 0.1)
    with candidate(tmp_path, GOOD, monkeypatch) as p:
        target = pg_new()
        try:
            with pytest.raises(bk.BackupRefused, match="still being made"):
                run_trial(tmp_path, target, p, timeout_seconds=1)
        finally:
            arrive.set()
        deadline = time.monotonic() + 30
        while databases("erpclaw\\_restore\\_%") and time.monotonic() < deadline:
            time.sleep(0.1)
        nothing_published(target)
