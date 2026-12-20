"""Execution of hosted-consent functions is restricted to their callers."""
import pytest
from sqlalchemy.engine import make_url

from erpclaw_core.grants import privilege_differences


@pytest.mark.postgres_only("roles and grants")
def test_public_execute_is_reported(engine, runtime_login):
    role = make_url(runtime_login).username
    with engine.begin() as conn:
        conn.exec_driver_sql('GRANT EXECUTE ON FUNCTION erpclaw_hosted_consent_commit(text, text, text) TO PUBLIC')
        assert any('erpclaw_hosted_consent_commit' in d for d in privilege_differences(conn, role))

import importlib
import secrets

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import approvals, models as m
from erpclaw_core.grants import (GrantsRefused, apply_grants, revoke_consent_executors,
                                 validate_runtime_session, verify_grants)
from test_hosted_consent_cards import proposal

COMMIT = 'erpclaw_hosted_consent_commit(text, text, text)'
WITHDRAW = 'erpclaw_hosted_consent_restore_withdraw()'


def acl(conn, signature):
    return set(conn.execute(text("SELECT COALESCE(r.rolname, 'PUBLIC') FROM pg_proc p "
        "CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a "
        "LEFT JOIN pg_roles r ON r.oid = a.grantee WHERE p.oid = CAST(:sig AS regprocedure) "
        "AND a.privilege_type = 'EXECUTE'"), {'sig': signature}).scalars())


def migration(conn, action):
    mod = importlib.import_module('erpclaw_core.migrations.versions.0023_hosted_consent_execute')
    with Operations.context(MigrationContext.configure(conn)):
        getattr(mod, action)()


@pytest.fixture
def extra_roles(engine):
    roles = ['consent_' + secrets.token_hex(6) for _ in range(3)]
    with engine.begin() as conn:
        for role in roles:
            conn.exec_driver_sql(f'CREATE ROLE {role} NOINHERIT LOGIN')
    yield roles
    with engine.begin() as conn:
        for role in roles:
            conn.exec_driver_sql(f'DROP OWNED BY {role} CASCADE')
        for role in roles:
            conn.exec_driver_sql(f'DROP ROLE {role}')


@pytest.mark.postgres_only("roles and grants")
def test_acl_and_unrelated_login(engine, runtime_login, extra_roles):
    role = make_url(runtime_login).username
    other = extra_roles[0]
    with engine.begin() as conn:
        owner = conn.exec_driver_sql('SELECT current_user').scalar_one()
        assert acl(conn, COMMIT) == {owner, role}
        assert acl(conn, WITHDRAW) == {owner}
        conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA public TO {other}')
        conn.exec_driver_sql(f'GRANT CONNECT ON DATABASE "{conn.exec_driver_sql("SELECT current_database()").scalar_one()}" TO {other}')
        conn.exec_driver_sql(f'SET LOCAL ROLE {other}')
        with pytest.raises(DBAPIError) as error, conn.begin_nested():
            conn.exec_driver_sql("SELECT erpclaw_hosted_consent_commit('a', 'b', 'c')")
        assert error.value.orig.sqlstate == '42501'


@pytest.mark.postgres_only("roles and grants")
def test_third_grantee_and_withdraw_denied(engine, runtime_login, extra_roles):
    role = make_url(runtime_login).username
    other = extra_roles[0]
    with engine.begin() as conn:
        conn.exec_driver_sql(f'GRANT EXECUTE ON FUNCTION {COMMIT} TO {other}')
        assert any('commit' in d for d in privilege_differences(conn, role))
        with pytest.raises(GrantsRefused):
            verify_grants(conn, role)
        apply_grants(conn, role)
        conn.exec_driver_sql(f'GRANT EXECUTE ON FUNCTION {WITHDRAW} TO {role}')
        with pytest.raises(GrantsRefused):
            verify_grants(conn, role)
        apply_grants(conn, role)
    runtime = create_engine(runtime_login)
    try:
        with runtime.begin() as conn, pytest.raises(DBAPIError) as error:
            conn.exec_driver_sql('SELECT erpclaw_hosted_consent_restore_withdraw()')
        assert error.value.orig.sqlstate == '42501'
    finally:
        runtime.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_memberships_do_not_create_acl_grantees(engine, runtime_login, extra_roles):
    role = make_url(runtime_login).username
    direct, intermediate, indirect = extra_roles
    with engine.begin() as conn:
        owner = conn.exec_driver_sql('SELECT current_user').scalar_one()
        conn.exec_driver_sql(f'GRANT {role} TO {direct}, {intermediate}')
        conn.exec_driver_sql(f'GRANT {intermediate} TO {indirect}')
        conn.exec_driver_sql(f'GRANT {owner} TO {indirect}')
        verify_grants(conn, role)


@pytest.mark.postgres_only("migration history")
def test_migration_cascades_grant_chains(engine, runtime_login, extra_roles):
    role = make_url(runtime_login).username
    first, second, _ = extra_roles
    with engine.begin() as conn:
        migration(conn, 'downgrade')
        conn.exec_driver_sql(f'GRANT EXECUTE ON FUNCTION {COMMIT} TO {first} WITH GRANT OPTION')
        conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA public TO {first}')
        conn.exec_driver_sql(f'SET LOCAL ROLE {first}')
        conn.exec_driver_sql(f'GRANT EXECUTE ON FUNCTION {COMMIT} TO {second}')
        conn.exec_driver_sql('RESET ROLE')
        migration(conn, 'upgrade')
        owner = conn.exec_driver_sql('SELECT current_user').scalar_one()
        assert acl(conn, COMMIT) == {owner}
        assert not conn.execute(text('SELECT has_function_privilege(:r, CAST(:s AS regprocedure), :p)'),
                                {'r': role, 's': COMMIT, 'p': 'EXECUTE'}).scalar_one()
        apply_grants(conn, role)


@pytest.mark.postgres_only("migration history")
def test_migration_round_trip_restores_created_acl(engine, runtime_login):
    role = make_url(runtime_login).username
    with engine.begin() as conn:
        migration(conn, 'downgrade')
        before = conn.execute(text('SELECT proacl::text FROM pg_proc WHERE oid = CAST(:sig AS regprocedure)'), {'sig': COMMIT}).scalar_one()
        migration(conn, 'upgrade')
        migration(conn, 'downgrade')
        after = conn.execute(text('SELECT proacl::text FROM pg_proc WHERE oid = CAST(:sig AS regprocedure)'), {'sig': COMMIT}).scalar_one()
        assert before == after
        migration(conn, 'upgrade')
        apply_grants(conn, role)


def test_runtime_proposal_and_approval_creates_live_consent(engine, runtime_login):
    runtime = create_engine(runtime_login)
    try:
        card = proposal(runtime)
        assert approvals.approve(runtime, card.approval_id, card.digest).status == 'committed'
        with engine.connect() as conn:
            assert conn.execute(m.hosted_books_consent.select().where(m.hosted_books_consent.c.status == 'live')).first()
    finally:
        runtime.dispose()


@pytest.mark.postgres_only("roles and grants")
def test_running_runtime_fails_closed_then_recovers(engine, runtime_login):
    role = make_url(runtime_login).username
    runtime = create_engine(runtime_login)
    try:
        card = proposal(runtime)
        with engine.begin() as conn:
            revoke_consent_executors(conn)
        with pytest.raises(GrantsRefused):
            validate_runtime_session(runtime)
        with pytest.raises(DBAPIError) as error:
            approvals.approve(runtime, card.approval_id, card.digest)
        assert error.value.orig.sqlstate == '42501'
        with engine.connect() as conn:
            assert not conn.execute(m.hosted_books_consent.select()).first()
        with engine.begin() as conn:
            apply_grants(conn, role)
        validate_runtime_session(runtime)
        assert approvals.approve(runtime, card.approval_id, card.digest).status == 'committed'
        with engine.connect() as conn:
            assert conn.execute(m.hosted_books_consent.select().where(m.hosted_books_consent.c.status == 'live')).first()
    finally:
        runtime.dispose()


@pytest.mark.parametrize('present', ['neither', 'commit', 'both'])
@pytest.mark.postgres_only("PostgreSQL catalogs")
def test_each_function_can_be_absent(engine, runtime_login, present):
    role = make_url(runtime_login).username
    with engine.begin() as conn:
        with conn.begin_nested() as savepoint:
            if present != 'both':
                conn.exec_driver_sql(f'DROP FUNCTION {WITHDRAW}')
            if present == 'neither':
                conn.exec_driver_sql(f'DROP FUNCTION {COMMIT}')
            apply_grants(conn, role)
            verify_grants(conn, role)
            savepoint.rollback()


@pytest.mark.postgres_only("migration history")
def test_default_grantee_removed_by_upgrade(engine, runtime_login, extra_roles):
    role = make_url(runtime_login).username
    other = extra_roles[0]
    with engine.begin() as conn:
        conn.exec_driver_sql(f'ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO {other}')
        migration(conn, 'downgrade')
        assert other in acl(conn, COMMIT)
        migration(conn, 'upgrade')
        assert other not in acl(conn, COMMIT)
        conn.exec_driver_sql(f'ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM {other}')
        apply_grants(conn, role)


@pytest.mark.parametrize('upgrade', [False, True])
@pytest.mark.postgres_only("roles and grants")
def test_restore_without_role_revokes_then_grants(engine, runtime_login, target, tmp_path, upgrade, monkeypatch):
    from erpclaw_core import backup, backup_reflect, restore_upgrade
    role = make_url(runtime_login).username
    path = tmp_path / 'backup'
    (backup_reflect.backup if upgrade else backup.backup)(engine, path)
    seeded = []
    if upgrade:
        def hook(step, conn=None, **kwargs):
            if step == 'migrating':
                conn.exec_driver_sql(f'GRANT EXECUTE ON FUNCTION {COMMIT} TO PUBLIC')
                assert 'PUBLIC' in acl(conn, COMMIT)
                seeded.append(True)
        monkeypatch.setattr(restore_upgrade, '_HOOK', hook)
    else:
        connections = []
        begin = backup._PostgresStage.begin

        def capture(stage, conn):
            begin(stage, conn)
            connections.append(conn)

        def hook(step, **kwargs):
            if step == 'inserted':
                conn = connections[-1]
                conn.exec_driver_sql(f'GRANT EXECUTE ON FUNCTION {COMMIT} TO PUBLIC')
                assert 'PUBLIC' in acl(conn, COMMIT)
                seeded.append(True)
        monkeypatch.setattr(backup._PostgresStage, 'begin', capture)
        monkeypatch.setattr(backup, '_HOOK', hook)
    (restore_upgrade.restore if upgrade else backup.restore)(path, target)
    assert seeded == [True]
    restored = create_engine(make_url(target.server_url).set(database=target.name))
    try:
        with restored.begin() as conn:
            owner = conn.exec_driver_sql('SELECT current_user').scalar_one()
            assert acl(conn, COMMIT) == {owner}
            apply_grants(conn, role)
            assert acl(conn, COMMIT) == {owner, role}
    finally:
        restored.dispose()


from test_hosted_consent_table import target  # noqa: F401,E402


@pytest.mark.parametrize('revision', ['0019', '0021', '0022'])
@pytest.mark.postgres_only("migration history")
def test_grants_at_migration_revisions(engine, runtime_login, revision):
    from conftest import drop_everything
    from erpclaw_core import migrate

    role = make_url(runtime_login).username
    drop_everything(engine)
    with engine.begin() as conn:
        migrate.upgrade(conn, revision)
        apply_grants(conn, role)
        verify_grants(conn, role)
        found = {name for name, in conn.execute(text(
            "SELECT proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = current_schema() AND proname IN "
            "('erpclaw_hosted_consent_commit', 'erpclaw_hosted_consent_restore_withdraw')"))}
        assert len(found) == {'0019': 0, '0021': 1, '0022': 2}[revision]
