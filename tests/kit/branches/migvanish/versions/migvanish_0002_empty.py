"""The vanishing-rows branch's second revision: it empties its own table.

Revision ID: migvanish_0002
Revises: migvanish_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'migvanish_0002'
down_revision = 'migvanish_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.execute(sa.text("DELETE FROM migvanish_doc"))


def downgrade() -> None:
    pass
