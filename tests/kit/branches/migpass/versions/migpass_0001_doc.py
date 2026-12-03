"""The passing branch's first table.

Revision ID: migpass_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'migpass_0001'
down_revision = None
branch_labels = ('migpass',)
depends_on = None
creates = ('migpass_doc',)


def upgrade() -> None:
    op.create_table('migpass_doc', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    op.drop_table('migpass_doc')
