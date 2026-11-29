"""Bind hosted consent to an approval and prevent changes except withdrawal.

Revision ID: 0021
Revises: 0019
Data class: schema
"""
from alembic import op
from sqlalchemy import text

revision = "0021"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    orphans = op.get_bind().execute(text("""
        SELECT count(*) FROM hosted_books_consent c
        WHERE NOT EXISTS (SELECT 1 FROM approval a WHERE a.id = c.approval_id)
    """)).scalar_one()
    if orphans:
        raise RuntimeError(f"hosted_books_consent has {orphans} orphan approval references")
    op.execute("""
        CREATE FUNCTION erpclaw_consent_company_lock() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(1919511099);
            RETURN NEW;
        END $$
    """)
    op.execute("CREATE TRIGGER hosted_consent_company_lock BEFORE INSERT ON company "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_consent_company_lock()")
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
    op.create_foreign_key("fk_hosted_consent_approval", "hosted_books_consent", "approval",
                          ["approval_id"], ["id"])
    op.execute("""
        CREATE FUNCTION erpclaw_hosted_consent_one_way() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF OLD.status <> 'live' OR NEW.status <> 'withdrawn'
               OR (to_jsonb(NEW) - 'status') IS DISTINCT FROM (to_jsonb(OLD) - 'status') THEN
                RAISE EXCEPTION 'Hosted consent can only be withdrawn.' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("CREATE TRIGGER hosted_consent_one_way BEFORE UPDATE ON hosted_books_consent "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_hosted_consent_one_way()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
