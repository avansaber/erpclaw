"""The company on the outbox child tables: attempts and attachments carry their message's company.

Revision ID: 0032
Revises: 0031
Data class: schema and backfill

`outbox_attempt` and `outbox_attachment` gain `company_id`, backfilled from the
parent `outbox` row; a child row whose `outbox_id` dangles keeps NULL and fails
the NOT NULL step instead of guessing a company (none can dangle: plain foreign
keys already hold). `outbox` gains `uq_outbox_company_id`, trivially satisfied
(`id` is already unique), only to anchor the composite foreign keys, so a child
row cannot name another company's message.

Downgrade is refused because this revision holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0032'
down_revision = '0031'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.add_column('outbox_attempt', sa.Column('company_id', sa.String(length=36), nullable=True))
    op.add_column('outbox_attachment', sa.Column('company_id', sa.String(length=36), nullable=True))

    op.execute("UPDATE outbox_attempt SET company_id = outbox.company_id FROM outbox "
               "WHERE outbox.id = outbox_attempt.outbox_id")
    op.execute("UPDATE outbox_attachment SET company_id = outbox.company_id FROM outbox "
               "WHERE outbox.id = outbox_attachment.outbox_id")

    op.alter_column('outbox_attempt', 'company_id', existing_type=sa.String(length=36), nullable=False)
    op.alter_column('outbox_attachment', 'company_id', existing_type=sa.String(length=36), nullable=False)

    op.create_unique_constraint('uq_outbox_company_id', 'outbox', ['company_id', 'id'])

    op.create_foreign_key('fk_outbox_attempt_outbox', 'outbox_attempt', 'outbox',
                          ['company_id', 'outbox_id'], ['company_id', 'id'])
    op.create_foreign_key('fk_outbox_attachment_outbox', 'outbox_attachment', 'outbox',
                          ['company_id', 'outbox_id'], ['company_id', 'id'])
    op.create_foreign_key('fk_outbox_attempt_company', 'outbox_attempt', 'company', ['company_id'], ['id'])
    op.create_foreign_key('fk_outbox_attachment_company', 'outbox_attachment', 'company', ['company_id'], ['id'])


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
