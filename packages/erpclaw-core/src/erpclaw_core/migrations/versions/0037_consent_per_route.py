"""One live hosted-model consent per company and route.

Revision ID: 0037
Revises: 0036
Data class: schema

The same route is the same profile_name, provider, model_id and
endpoint_host, whatever the wording, route and retention versions. The
live consent index covers (company_id, profile_name, provider, model_id,
endpoint_host) instead of company_id alone, keeping its name, so each
route holds its own live consent. The commit function withdraws every
older live row of the same company and route (by those four columns,
not by the digest) before inserting the new live row; a live row of
another route stays.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0037'
down_revision = '0036'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index('uq_hosted_books_consent_live', table_name='hosted_books_consent')
    op.create_index('uq_hosted_books_consent_live', 'hosted_books_consent',
                    ['company_id', 'profile_name', 'provider', 'model_id', 'endpoint_host'],
                    unique=True, postgresql_where=sa.text("status = 'live'"))
    op.execute("""
        CREATE OR REPLACE FUNCTION erpclaw_hosted_consent_commit(p_approval_id text, p_company_id text, p_route_digest text)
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
            UPDATE public.hosted_books_consent SET status = 'withdrawn'
            WHERE company_id = a.company_id AND status = 'live'
              AND profile_name = args->>'profile_name' AND provider = args->>'provider'
              AND model_id = args->>'model_id' AND endpoint_host = args->>'endpoint_host';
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


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
