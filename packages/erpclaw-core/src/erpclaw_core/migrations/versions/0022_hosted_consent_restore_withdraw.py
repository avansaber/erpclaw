"""Withdraw hosted consent after restore.

Revision ID: 0022
Revises: 0021
Data class: schema
"""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION erpclaw_hosted_consent_restore_withdraw() RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            WITH withdrawn AS (
                UPDATE public.hosted_books_consent SET status = 'withdrawn'
                WHERE status = 'live' RETURNING company_id, operation_key
            )
            INSERT INTO public.audit_log
                (id, company_id, at, actor, action, document_type, document_id, approval_id, detail)
            SELECT gen_random_uuid()::text, company_id, now(), 'restore',
                   'hosted_consent_withdrawn', NULL, operation_key, NULL, '{"reason": "restore"}'
            FROM withdrawn;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION erpclaw_hosted_consent_restore_withdraw() FROM PUBLIC")
    op.execute("""
        DO $$
        DECLARE
            function_oid oid := 'erpclaw_hosted_consent_restore_withdraw()'::regprocedure;
            owner_oid oid;
            role_name name;
        BEGIN
            SELECT proowner INTO owner_oid FROM pg_proc WHERE oid = function_oid;
            FOR role_name IN
                SELECT r.rolname FROM pg_proc p,
                    LATERAL aclexplode(p.proacl) a JOIN pg_roles r ON r.oid = a.grantee
                WHERE p.oid = function_oid AND a.privilege_type = 'EXECUTE'
                    AND r.oid <> owner_oid
            LOOP
                EXECUTE format('REVOKE EXECUTE ON FUNCTION erpclaw_hosted_consent_restore_withdraw() FROM %I CASCADE', role_name);
            END LOOP;
            SELECT rolname INTO role_name FROM pg_roles WHERE oid = owner_oid;
            EXECUTE format('GRANT EXECUTE ON FUNCTION erpclaw_hosted_consent_restore_withdraw() TO %I', role_name);
            IF EXISTS (SELECT 1 FROM pg_proc p,
                       LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
                       WHERE p.oid = function_oid AND a.privilege_type = 'EXECUTE'
                       AND a.grantee <> owner_oid) THEN
                RAISE EXCEPTION 'restore withdrawal function has an unauthorized executor';
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION erpclaw_hosted_consent_restore_withdraw()")
