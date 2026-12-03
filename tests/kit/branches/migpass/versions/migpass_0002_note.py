"""The passing branch's second revision: one more column on its own table.

Revision ID: migpass_0002
Revises: migpass_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'migpass_0002'
down_revision = 'migpass_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.add_column('migpass_doc', sa.Column('note', sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column('migpass_doc', 'note')
