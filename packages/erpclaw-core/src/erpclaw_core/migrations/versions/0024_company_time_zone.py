"""Add the company time zone and protect ready books.

Revision ID: 0024
Revises: 0023
Data class: schema

Downgrade is refused because this revision holds books. A manual rollback restores
erpclaw_company_fixed_once_ready from revision 0014 before removing the column.
"""
from alembic import op
import sqlalchemy as sa

revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('company', sa.Column('time_zone', sa.String(64), nullable=True))
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_company_fixed_once_ready() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF OLD.status = 'ready' "
        "AND NOT pg_has_role(current_user, (SELECT c.relowner FROM pg_class c WHERE c.oid = TG_RELID), 'MEMBER') "
        "THEN IF (NEW.name, NEW.functional_currency, NEW.fiscal_year_start_month, NEW.date_order, NEW.status) "
        "IS DISTINCT FROM (OLD.name, OLD.functional_currency, OLD.fiscal_year_start_month, OLD.date_order, OLD.status) "
        "THEN RAISE EXCEPTION 'The company''s name, currency, fiscal year start and date order are fixed once the books are ready.'; END IF; "
        "IF NEW.time_zone IS DISTINCT FROM OLD.time_zone AND NOT (OLD.time_zone IS NULL AND NEW.time_zone IS NOT NULL) "
        "THEN RAISE EXCEPTION 'The company''s time zone can be set once and is fixed once the books are ready.'; END IF; "
        "END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
