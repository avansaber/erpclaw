"""A removal keeps its operation key on its own row.

Revision ID: 0038
Revises: 0037
Data class: schema

What it changes:
- `attachment.removed_operation_key`: the removal card's key, stored with
  `removed_at` and `removed_by` on the row the removal hides. Rows removed
  before keys were kept hold no value.
- `uq_attachment_removed_key`: two removals cannot share one key within a
  company (partial unique index, only where the key is not null).
The downgrade removes the index and the column.
"""
from alembic import op
import sqlalchemy as sa

revision = '0038'
down_revision = '0037'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('attachment', sa.Column('removed_operation_key', sa.String(length=36), nullable=True))
    op.create_index('uq_attachment_removed_key', 'attachment', ['company_id', 'removed_operation_key'],
                    unique=True, postgresql_where=sa.text('removed_operation_key IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_attachment_removed_key', table_name='attachment')
    op.drop_column('attachment', 'removed_operation_key')
