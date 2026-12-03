"""The vanishing-rows branch's own table.

Revision ID: migvanish_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'migvanish_0001'
down_revision = None
branch_labels = ('migvanish',)
depends_on = None
creates = ('migvanish_doc',)


def upgrade() -> None:
    op.create_table('migvanish_doc', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    op.drop_table('migvanish_doc')
