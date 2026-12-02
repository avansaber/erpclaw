"""a planted connector's branch: its one state table (tests only)

Revision ID: fetchprobe_0001
"""
from alembic import op
import sqlalchemy as sa

revision = 'fetchprobe_0001'
down_revision = None
branch_labels = ('fetchprobe',)
depends_on = None
creates = ('fetchprobe_state',)


def upgrade() -> None:
    op.create_table('fetchprobe_state', sa.Column('id', sa.String(length=36), nullable=False),
                    sa.Column('company_id', sa.String(length=36), nullable=False),
                    sa.Column('kind', sa.String(length=12), nullable=False),
                    sa.Column('resource', sa.String(length=40), nullable=False),
                    sa.Column('cursor', sa.String(length=80), nullable=True),
                    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
                    sa.Column('staged', sa.String(length=80), nullable=True),
                    sa.PrimaryKeyConstraint('id'))


def downgrade() -> None:
    raise NotImplementedError
