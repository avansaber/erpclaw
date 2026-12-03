"""The core-touching branch's own table.

Revision ID: migcore_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'migcore_0001'
down_revision = None
branch_labels = ('migcore',)
depends_on = None
creates = ('migcore_doc',)


def upgrade() -> None:
    op.create_table('migcore_doc', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    op.drop_table('migcore_doc')
