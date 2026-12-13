"""A card parked for another person; the one-pending index leaves out parked cards.

Revision ID: 0042
Revises: 0041
Data class: schema

What it changes:
- `approval` gains `parked` (boolean, not null, false by default): set when a card is made for a person other
  than its preparer to approve; every existing card is not such a card.
- `uq_approval_one_pending` leaves those cards out: a conversation still holds at most one pending card besides its
  parked cards.
Its downgrade first ends every pending parked card as expired (the index of the revision below cannot
hold them beside the conversation's own card), then restores the index and drops the column.
"""
from alembic import op
import sqlalchemy as sa

revision = '0042'
down_revision = '0041'
branch_labels = None
depends_on = None

_ONE_PENDING = "status = 'pending' AND conversation_id IS NOT NULL"
_EXPIRED = ('{"status":"expired","text":"That card expired after 24 hours. '
            'Ask again and I\'ll prepare a fresh one."}')


def upgrade() -> None:
    op.add_column('approval', sa.Column('parked', sa.Boolean(), nullable=False, server_default=sa.text('false')))
    op.drop_index('uq_approval_one_pending', table_name='approval')
    op.create_index('uq_approval_one_pending', 'approval', ['conversation_id'], unique=True,
                    postgresql_where=sa.text(_ONE_PENDING + " AND NOT parked"))


def downgrade() -> None:
    op.get_bind().execute(sa.text(
        "UPDATE approval SET status = 'expired', decided_at = now(), decision_json = :d "
        "WHERE status = 'pending' AND parked"), {"d": _EXPIRED})
    op.drop_index('uq_approval_one_pending', table_name='approval')
    op.create_index('uq_approval_one_pending', 'approval', ['conversation_id'], unique=True,
                    postgresql_where=sa.text(_ONE_PENDING))
    op.drop_column('approval', 'parked')
