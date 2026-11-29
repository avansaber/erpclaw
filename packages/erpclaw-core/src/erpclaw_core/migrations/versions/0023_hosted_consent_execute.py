"""Restrict hosted consent execution.

Revision ID: 0023
Revises: 0022
Data class: schema

Downgrade is an owner action that recreates the original function under current
default privileges, reopening its PUBLIC execution finding.
"""
from alembic import op

from erpclaw_core.grants import revoke_consent_executors

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    revoke_consent_executors(op.get_bind())


def downgrade() -> None:
    op.execute("DROP FUNCTION erpclaw_hosted_consent_commit(text, text, text)")
    op.execute("""
        CREATE FUNCTION erpclaw_hosted_consent_commit(p_approval_id text, p_company_id text, p_route_digest text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public AS $$
        DECLARE a public.approval%ROWTYPE;
        DECLARE args jsonb;
        BEGIN
            SELECT * INTO a FROM public.approval WHERE id = p_approval_id FOR SHARE;
            IF NOT FOUND OR a.company_id IS DISTINCT FROM p_company_id
               OR a.status <> 'consumed' OR a.contract <> 'consent_hosted_model'
               OR NOT EXISTS (SELECT 1 FROM public.operation_outcome o
                   WHERE o.approval_id = a.id AND o.key = a.operation_key
                     AND o.company_id = a.company_id AND o.status = 'committed'
                     AND o.card_digest = a.digest) THEN
                RAISE EXCEPTION 'Hosted consent approval evidence is invalid.' USING ERRCODE = '23514';
            END IF;
            args := a.args_json::jsonb;
            IF args->>'route_digest' IS DISTINCT FROM p_route_digest THEN
                RAISE EXCEPTION 'Hosted consent route evidence is invalid.' USING ERRCODE = '23514';
            END IF;
            INSERT INTO public.hosted_books_consent
                (company_id, profile_name, provider, model_id, endpoint_host, route_digest,
                 route_version, retention_version, wording_version, consented_at, consented_by,
                 status, approval_id, operation_key)
            VALUES (a.company_id, args->>'profile_name', args->>'provider', args->>'model_id',
                    args->>'endpoint_host', args->>'route_digest', args->>'route_version',
                    args->>'retention_version', args->>'wording_version', a.decided_at, a.approved_by,
                    'live', a.id, a.operation_key);
        END $$
    """)
