"""Restore withdraws hosted consent and proves its audit evidence."""
import datetime
import json
import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from erpclaw_core import backup as bk, backup_reflect, models as m, restore_upgrade
from test_hosted_consent_table import company_id, consent, privileged_consent_engine, target  # noqa: F401


def _seed(engine, company_id, live=True):
    with engine.begin() as conn:
        conn.execute(m.hosted_books_consent.insert().values(**consent(company_id, status="live" if live else "withdrawn")))


def _target_engine(target):
    return create_engine(make_url(target.server_url).set(database=target.name))


def _change(conn, kind):
    if kind == "column":
        conn.exec_driver_sql("ALTER TABLE hosted_books_consent DISABLE TRIGGER hosted_consent_one_way")
        conn.exec_driver_sql("UPDATE hosted_books_consent SET model_id = 'changed'")
        conn.exec_driver_sql("ALTER TABLE hosted_books_consent ENABLE TRIGGER hosted_consent_one_way")
    elif kind == "revived":
        conn.exec_driver_sql("ALTER TABLE hosted_books_consent DISABLE TRIGGER hosted_consent_one_way")
        conn.exec_driver_sql("UPDATE hosted_books_consent SET status = 'live'")
        conn.exec_driver_sql("ALTER TABLE hosted_books_consent ENABLE TRIGGER hosted_consent_one_way")
    else:
        conn.execute(m.audit_log.delete().where(m.audit_log.c.action == "hosted_consent_withdrawn"))


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize("live", [False, True])
@pytest.mark.postgres_only("created databases")
def test_restore_withdraws_and_audits(engine, company_id, target, tmp_path, upgrade, live):
    _seed(engine, company_id, live)
    path = tmp_path / "backup"
    (backup_reflect.backup if upgrade else bk.backup)(engine, path)
    (restore_upgrade.restore if upgrade else bk.restore)(path, target)
    restored = _target_engine(target)
    try:
        with restored.connect() as conn:
            assert conn.execute(select(m.hosted_books_consent.c.status)).scalar_one() == "withdrawn"
            rows = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "hosted_consent_withdrawn")).mappings().all()
            assert len(rows) == int(live)
            if live:
                row = rows[0]
                assert (row["company_id"], row["actor"], row["document_id"], row["approval_id"], row["document_type"]) == (company_id, "restore", "consent", None, None)
                assert json.loads(row["detail"]) == {"reason": "restore"}
        assert bk.verify(path, target) == []
    finally:
        restored.dispose()


@pytest.mark.parametrize("kind", ["column", "revived", "audit"])
@pytest.mark.postgres_only("created databases")
def test_post_commit_proof_refuses_tampering(engine, company_id, target, tmp_path, monkeypatch, kind):
    _seed(engine, company_id, live=kind != "revived")
    path = tmp_path / "backup"
    bk.backup(engine, path)
    def hook(step, stage=None, **kwargs):
        if step == "committed":
            staged = create_engine(make_url(target.server_url).set(database=stage.name))
            try:
                with staged.begin() as conn:
                    _change(conn, kind)
            finally:
                staged.dispose()
    monkeypatch.setattr(bk, "_HOOK", hook)
    with pytest.raises(bk.BackupRefused):
        bk.restore(path, target)


@pytest.mark.parametrize("kind", ["column", "revived", "audit"])
@pytest.mark.postgres_only("created databases")
def test_verify_refuses_tampering(engine, company_id, target, tmp_path, kind):
    _seed(engine, company_id, live=kind != "revived")
    path = tmp_path / "backup"
    bk.backup(engine, path)
    bk.restore(path, target)
    restored = _target_engine(target)
    try:
        with restored.begin() as conn:
            _change(conn, kind)
        assert bk.verify(path, target)
    finally:
        restored.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_runtime_cannot_execute_restore_function(runtime_login):
    runtime = create_engine(runtime_login)
    try:
        with runtime.begin() as conn, pytest.raises(DBAPIError) as error:
            conn.execute(text("SELECT erpclaw_hosted_consent_restore_withdraw()"))
        assert error.value.orig.sqlstate == "42501"
    finally:
        runtime.dispose()


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.postgres_only("created databases")
def test_failure_after_withdrawal_rolls_back_and_does_not_publish(engine, company_id, target, tmp_path, monkeypatch, upgrade):
    _seed(engine, company_id)
    path = tmp_path / "backup"
    (backup_reflect.backup if upgrade else bk.backup)(engine, path)
    original = bk._PostgresStage.check
    observed = []
    def check(stage, conn=None):
        original(stage, conn)
        if conn is not None and conn.execute(text("SELECT status FROM hosted_books_consent")).scalar() == "withdrawn":
            observed.append(True)
            raise RuntimeError("injected failure")
    monkeypatch.setattr(bk._PostgresStage, "check", check)
    with pytest.raises(RuntimeError, match="injected failure"):
        (restore_upgrade.restore if upgrade else bk.restore)(path, target)
    assert observed
    admin = create_engine(make_url(target.server_url).set(database="postgres"))
    try:
        with admin.connect() as conn:
            assert not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": target.name}).first()
    finally:
        admin.dispose()


@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.postgres_only("created databases")
def test_restore_refuses_live_row_reinstated_after_commit(engine, company_id, target, tmp_path, monkeypatch, upgrade):
    _seed(engine, company_id)
    path = tmp_path / "backup"
    (backup_reflect.backup if upgrade else bk.backup)(engine, path)

    def hook(step, stage=None, **kwargs):
        if step == ("migrated" if upgrade else "committed"):
            staged = create_engine(make_url(target.server_url).set(database=stage.name))
            try:
                with staged.begin() as conn:
                    _change(conn, "revived")
                    _change(conn, "audit")
            finally:
                staged.dispose()

    monkeypatch.setattr(restore_upgrade if upgrade else bk, "_HOOK", hook)
    with pytest.raises(bk.BackupRefused):
        (restore_upgrade.restore if upgrade else bk.restore)(path, target)


@pytest.mark.postgres_only("created databases")
def test_verify_refuses_live_row_reinstated_without_audit(engine, company_id, target, tmp_path):
    _seed(engine, company_id)
    path = tmp_path / "backup"
    bk.backup(engine, path)
    bk.restore(path, target)
    restored = _target_engine(target)
    try:
        with restored.begin() as conn:
            _change(conn, "revived")
            _change(conn, "audit")
        assert bk.verify(path, target)
    finally:
        restored.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_migration_revokes_runtime_default_execute(engine, runtime_login):
    import importlib
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = importlib.import_module("erpclaw_core.migrations.versions.0022_hosted_consent_restore_withdraw")
    role = make_url(runtime_login).username
    with engine.begin() as conn:
        quoted = conn.dialect.identifier_preparer.quote(role)
        conn.exec_driver_sql(f"ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO {quoted}")
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            migration.upgrade()
        assert not conn.execute(text("SELECT has_function_privilege(:role, "
                                     "'erpclaw_hosted_consent_restore_withdraw()', 'EXECUTE')"),
                                {"role": role}).scalar_one()
        conn.exec_driver_sql(f"ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM {quoted}")


def test_migration_verifier_refuses_unexpected_grantee(engine, runtime_login, monkeypatch):
    import importlib
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = importlib.import_module("erpclaw_core.migrations.versions.0022_hosted_consent_restore_withdraw")
    role = make_url(runtime_login).username
    original = migration.op.execute
    def inject(statement, *args, **kwargs):
        if "IF EXISTS (SELECT 1 FROM pg_proc p," in str(statement):
            statement = str(statement).replace(
                "IF EXISTS (SELECT 1 FROM pg_proc p,",
                f"EXECUTE format('GRANT EXECUTE ON FUNCTION erpclaw_hosted_consent_restore_withdraw() TO %I', '{role}');\n"
                "            IF EXISTS (SELECT 1 FROM pg_proc p,")
        return original(statement, *args, **kwargs)
    with engine.begin() as conn:
        with pytest.raises(DBAPIError), conn.begin_nested():
            with Operations.context(MigrationContext.configure(conn)):
                migration.downgrade()
                monkeypatch.setattr(migration.op, 'execute', inject)
                migration.upgrade()


@pytest.mark.postgres_only("roles and grants")
def test_migration_allows_owner_member(engine):
    import importlib
    import secrets
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = importlib.import_module("erpclaw_core.migrations.versions.0022_hosted_consent_restore_withdraw")
    role = 'consent_member_' + secrets.token_hex(4)
    with engine.begin() as conn:
        owner = conn.exec_driver_sql('SELECT current_user').scalar_one()
        conn.exec_driver_sql(f'CREATE ROLE {role} LOGIN NOINHERIT')
        conn.exec_driver_sql(f'GRANT {owner} TO {role}')
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
            migration.upgrade()
        conn.exec_driver_sql(f'DROP ROLE {role}')


def _audit_line(row_id, actor, action="currency_not_added", detail='{"revision": "0046"}'):
    return json.dumps({"id": row_id, "company_id": "c1", "actor": actor, "action": action, "detail": detail},
                      separators=(",", ":"))


def test_the_upgrade_own_audit_rows_join_the_backup_rows_before_the_consent_proof():
    """A restore that upgrades older books lets the audit rows of a migration it applied (actor upgrade, naming that
    revision) join the backup's before it proves the consent; a backup row lost refuses."""
    backup = [_audit_line("a1", "owner", "commit:create_invoice")]
    upgraded = backup + [_audit_line("u1", "upgrade")]
    assert restore_upgrade._upgraded_audit(backup, upgraded, {"0046"}) == upgraded
    assert restore_upgrade._upgraded_audit(backup, backup, set()) == backup
    with pytest.raises(bk.BackupRefused, match="removed or changed a row"):
        restore_upgrade._upgraded_audit(backup, [_audit_line("u1", "upgrade")], {"0046"})


def _iso_revision():
    """The ISO currency revision's own module, so a test writes its audit rows exactly as it does."""
    import importlib.util

    from erpclaw_core.migrate import CORE_VERSIONS

    [path] = sorted(CORE_VERSIONS.glob("*_iso_currency_rows.py"))
    spec = importlib.util.spec_from_file_location("iso_currency_rows_revision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _restore_adding(engine, company_id, target, tmp_path, monkeypatch, add, applied=None):
    """A restore of books holding a consent, through the upgrade route, where `add` writes into the audit log while
    the migrations run; `applied` stands for the revisions a restore of older books applies (none for these books)."""
    _seed(engine, company_id)
    path = tmp_path / "backup"
    backup_reflect.backup(engine, path)

    def hook(step, conn=None, **kwargs):
        if step == "migrating":
            add(conn)

    monkeypatch.setattr(restore_upgrade, "_HOOK", hook)
    if applied is not None:
        monkeypatch.setattr(restore_upgrade, "_applied_revisions", lambda recorded, migrated: set(applied))
    restore_upgrade.restore(path, target)


def _row(company_id, actor, action, detail):
    return m.audit_log.insert().values(id=str(uuid.uuid4()), company_id=company_id,
                                       at=datetime.datetime.now(datetime.timezone.utc), actor=actor, action=action,
                                       detail=json.dumps(detail))


@pytest.mark.postgres_only("created databases")
def test_a_restore_keeps_the_audit_rows_of_a_revision_it_applied(engine, company_id, target, tmp_path, monkeypatch):
    """The ISO currency revision's own rows (actor upgrade, naming 0046), in a restore that applied 0046, join the
    backup's rows, and the restore publishes with the consent withdrawn."""
    iso = _iso_revision()
    _restore_adding(engine, company_id, target, tmp_path, monkeypatch,
                    lambda conn: iso._audit(conn, "currency_not_added", "not_added", {"codes": ["VED"],
                                            "reason": "a scale check of these books does not accept them"}),
                    applied={"0046"})
    restored = _target_engine(target)
    try:
        with restored.connect() as conn:
            row = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "currency_not_added")).mappings().one()
            assert (row["actor"], json.loads(row["detail"])["revision"]) == ("upgrade", "0046")
            assert conn.execute(select(m.hosted_books_consent.c.status)).scalar_one() == "withdrawn"
    finally:
        restored.dispose()


@pytest.mark.postgres_only("created databases")
def test_an_upgrade_row_that_names_no_revision_refuses_the_restore(engine, company_id, target, tmp_path, monkeypatch):
    with pytest.raises(bk.BackupRefused, match="names no revision this restore applied"):
        _restore_adding(engine, company_id, target, tmp_path, monkeypatch,
                        lambda conn: conn.execute(_row(company_id, "upgrade", "currency_not_added", {"codes": ["VED"]})),
                        applied={"0046"})


@pytest.mark.postgres_only("created databases")
def test_an_upgrade_row_of_a_revision_this_restore_did_not_apply_refuses(engine, company_id, target, tmp_path,
                                                                          monkeypatch):
    """Books at this program's head: the restore applies no revision, so a row naming 0046 is not one of its own."""
    with pytest.raises(bk.BackupRefused, match="names no revision this restore applied"):
        _restore_adding(engine, company_id, target, tmp_path, monkeypatch,
                        lambda conn: conn.execute(_row(company_id, "upgrade", "currency_not_added",
                                                       {"codes": ["VED"], "revision": "0046"})))


@pytest.mark.postgres_only("created databases")
def test_an_upgrade_row_about_the_consent_refuses_the_restore(engine, company_id, target, tmp_path, monkeypatch):
    with pytest.raises(bk.BackupRefused, match="about the hosted-model consent"):
        _restore_adding(engine, company_id, target, tmp_path, monkeypatch,
                        lambda conn: conn.execute(_row(company_id, "upgrade", "hosted_consent_withdrawn",
                                                       {"revision": "0046"})),
                        applied={"0046"})


@pytest.mark.postgres_only("roles and grants")
def test_an_added_row_of_another_actor_refuses_the_restore(engine, company_id, target, tmp_path, monkeypatch):
    with pytest.raises(bk.BackupRefused, match="no migration wrote"):
        _restore_adding(engine, company_id, target, tmp_path, monkeypatch,
                        lambda conn: conn.execute(_row(company_id, "owner", "currency_not_added",
                                                       {"revision": "0046"})),
                        applied={"0046"})
