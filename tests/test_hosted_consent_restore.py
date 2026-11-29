"""Restore withdraws hosted consent and proves its audit evidence."""
import json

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


def test_runtime_cannot_execute_restore_function(runtime_login):
    runtime = create_engine(runtime_login)
    try:
        with runtime.begin() as conn, pytest.raises(DBAPIError) as error:
            conn.execute(text("SELECT erpclaw_hosted_consent_restore_withdraw()"))
        assert error.value.orig.sqlstate == "42501"
    finally:
        runtime.dispose()


@pytest.mark.parametrize("upgrade", [False, True])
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
