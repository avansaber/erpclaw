"""People by card: a card may insert a person and their rights.

Revision ID: 0025
Revises: 0024
Data class: schema

Downgrade is refused because this revision holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_person_must_be_person() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NOT pg_has_role(current_user, (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'MEMBER') "
        "AND (NEW.kind IS DISTINCT FROM 'person' OR NEW.disabled IS DISTINCT FROM FALSE "
        "OR NEW.grants_version IS DISTINCT FROM 1 OR NEW.token_sha256 IS NOT NULL) "
        "THEN RAISE EXCEPTION 'A person added by card must be an enabled person with version one and no token.'; "
        "END IF; RETURN NEW; END $$")
    op.execute("CREATE TRIGGER person_must_be_person BEFORE INSERT ON principal "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_person_must_be_person()")
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_person_grant_limited() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NOT pg_has_role(current_user, (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'MEMBER') "
        "AND NEW.permission NOT IN ('view', 'draft', 'approve', 'post', 'reverse', 'close_period', 'export') "
        "THEN RAISE EXCEPTION 'A person card may only grant view, draft, approve, post, reverse, close_period or export.'; "
        "END IF; RETURN NEW; END $$")
    op.execute("CREATE TRIGGER person_grant_limited BEFORE INSERT ON principal_grant "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_person_grant_limited()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
