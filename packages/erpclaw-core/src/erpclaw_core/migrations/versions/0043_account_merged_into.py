"""An account gains the account it is merged into.

Revision ID: 0043
Revises: 0042
Data class: schema

What it changes:
- `account` gains a nullable `merged_into_id`: a merged account is frozen and points at the live account of the
  same root and role that now counts its lines. Every existing account gets null; no posted line moves.
- `fk_account_merged_into` keeps the pointer inside the company: (company_id, merged_into_id) refers to
  (company_id, id) of `account`, as the parent reference does.
Its downgrade drops the reference and the column; it refuses while an account is merged, so no merge is lost
without a word.
"""
from alembic import op
import sqlalchemy as sa

revision = '0043'
down_revision = '0042'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('account', sa.Column('merged_into_id', sa.String(length=36), nullable=True))
    op.create_foreign_key('fk_account_merged_into', 'account', 'account',
                          ['company_id', 'merged_into_id'], ['company_id', 'id'])


def downgrade() -> None:
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM account WHERE merged_into_id IS NOT NULL) THEN "
               "RAISE EXCEPTION 'an account is merged; this downgrade would lose where it points'; END IF; END $$")
    op.drop_constraint('fk_account_merged_into', 'account', type_='foreignkey')
    op.drop_column('account', 'merged_into_id')
