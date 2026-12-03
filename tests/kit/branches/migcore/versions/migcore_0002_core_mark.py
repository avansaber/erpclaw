"""The core-touching branch's second revision: a column on a table it does not own.

Revision ID: migcore_0002
Revises: migcore_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'migcore_0002'
down_revision = 'migcore_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.add_column('party', sa.Column('migcore_mark', sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column('party', 'migcore_mark')
