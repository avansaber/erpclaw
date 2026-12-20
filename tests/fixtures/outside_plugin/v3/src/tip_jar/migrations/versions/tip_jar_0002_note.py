"""a nullable note on the tip

Revision ID: tip_jar_0002
Revises: tip_jar_0001
Data class: schema

One nullable column, so old rows stay valid. The downgrade drops it: the
contract kit runs the branch down and up on throwaway books, while the
books update never runs it.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tip_jar_0002'
down_revision = 'tip_jar_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.add_column('tip_jar_tip', sa.Column('note', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('tip_jar_tip', 'note')
