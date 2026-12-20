"""A person withdraws a hosted-model consent.

Revision ID: 0049
Revises: 0048
Data class: schema

The function withdraws the grant in the card's read set and records the approving
person in the audit log. Existing consents are unchanged by the migration.
A pending withdrawal card prevents downgrade.
"""
from alembic import op
import sqlalchemy as sa

revision = '0049'
down_revision = '0048'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION erpclaw_hosted_consent_withdraw(p_approval_id text) RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE a public.approval%ROWTYPE;
        DECLARE args jsonb;
        DECLARE who text;
        DECLARE withdrawn integer;
        BEGIN
            PERFORM pg_advisory_xact_lock(1919511099);
            SELECT * INTO a FROM public.approval WHERE id = p_approval_id FOR SHARE;
            IF NOT FOUND OR a.status <> 'consumed' OR a.contract <> 'withdraw_hosted_consent'
               OR a.approved_by IS NULL
               OR NOT EXISTS (SELECT 1 FROM public.operation_outcome o WHERE o.approval_id = a.id
                              AND o.key = a.operation_key AND o.company_id = a.company_id
                              AND o.status = 'committed' AND o.card_digest = a.digest) THEN
                RAISE EXCEPTION 'Hosted consent withdrawal evidence is invalid.' USING ERRCODE = '23514';
            END IF;
            args := a.args_json::jsonb;
            SELECT p.name INTO who FROM public.principal p
            WHERE p.id = a.approved_by AND p.kind = 'person' AND NOT p.disabled
              AND p.grants_version = a.approver_grants_version
              AND 3 = (SELECT count(DISTINCT g.permission) FROM public.principal_grant g
                       WHERE g.principal_id = p.id AND g.company_id = a.company_id
                         AND g.permission IN ('approve', 'post', 'manage_secrets'))
            FOR SHARE OF p;
            IF who IS NULL OR jsonb_array_length(a.read_set_json::jsonb) <> 1
               OR (a.read_set_json::jsonb #>> '{0,0}') IS DISTINCT FROM 'approval' THEN
                RAISE EXCEPTION 'Hosted consent withdrawal evidence is invalid.' USING ERRCODE = '23514';
            END IF;
            WITH ended AS (
                UPDATE public.hosted_books_consent SET status = 'withdrawn'
                WHERE company_id = a.company_id AND status = 'live'
                  AND approval_id = (a.read_set_json::jsonb #>> '{0,1}')
                  AND (args->>'consent_id' IS NULL OR approval_id = args->>'consent_id')
                  AND provider = args->>'provider' AND model_id = args->>'model'
                RETURNING company_id, operation_key
            )
            INSERT INTO public.audit_log
                (id, company_id, at, actor, action, document_type, document_id, approval_id, detail)
            SELECT gen_random_uuid()::text, company_id, now(), who,
                   'hosted_consent_withdrawn', NULL, operation_key, a.id, '{"reason": "withdrawn"}'
            FROM ended;
            GET DIAGNOSTICS withdrawn = ROW_COUNT;
            IF withdrawn <> 1 THEN
                RAISE EXCEPTION 'Hosted consent withdrawal evidence is invalid.' USING ERRCODE = '23514';
            END IF;
            RETURN withdrawn;
        END $$
    """)
    op.execute("REVOKE ALL ON FUNCTION erpclaw_hosted_consent_withdraw(text) FROM PUBLIC")


def downgrade() -> None:
    if op.get_bind().get_isolation_level() != "READ COMMITTED":
        raise RuntimeError("Downgrading hosted consent withdrawal requires READ COMMITTED isolation.")
    op.execute("SELECT pg_advisory_xact_lock(1919511099)")
    if op.get_bind().execute(sa.text(
            "SELECT 1 FROM approval WHERE contract = 'withdraw_hosted_consent' AND status = 'pending' LIMIT 1"
    )).first() is not None:
        raise RuntimeError("A withdrawal card still has pending status.")
    op.execute("DROP FUNCTION erpclaw_hosted_consent_withdraw(text)")
