"""Held uploads and document attachments (the core half).

Revision ID: 0036
Revises: 0035
Data class: schema

What it changes:
- `upload`: bytes from outside, held for 24 hours outside the books; the bytes live in a holding folder under the
  files root, not in `file_object`.
- `attachment`: a stored file kept with a document (an invoice, an estimate or a recurring schedule); removal hides
  the row, the bytes stay.
- `file_object.media_type`: PDF, PNG or JPEG (was PDF only).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None

MAX_SIZE = 10 * 1024 * 1024  # written out, so a later change to the limit never changes this revision
MEDIA_TYPES = "'application/pdf','image/png','image/jpeg'"


def upgrade() -> None:
    op.create_table(
        'upload',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('company.id', ondelete='RESTRICT'),
                  nullable=False),
        sa.Column('person', sa.String(length=100), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('media_type', sa.String(length=100), nullable=False),
        sa.Column('size', sa.BigInteger(), nullable=False),
        sa.Column('sha256', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name='ck_upload_sha256'),
        sa.CheckConstraint(f"size > 0 AND size <= {MAX_SIZE}", name='ck_upload_size'),
        sa.CheckConstraint(f'media_type in ({MEDIA_TYPES})', name='ck_upload_media_type'),
        sa.CheckConstraint('expires_at > created_at', name='ck_upload_expiry'),
    )
    op.create_index('ix_upload_person', 'upload', ['company_id', 'person'])
    op.create_index('ix_upload_expires', 'upload', ['expires_at'])
    op.create_table(
        'attachment',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('company.id', ondelete='RESTRICT'),
                  nullable=False),
        sa.Column('file_id', sa.String(length=36), sa.ForeignKey('file_object.id', ondelete='RESTRICT'),
                  nullable=False),
        sa.Column('voucher_type', sa.String(length=40), nullable=False),
        sa.Column('voucher_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('copy_to_invoice', sa.Boolean(), nullable=False, default=False),
        sa.Column('added_by', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('removed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('removed_by', sa.String(length=100), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.CheckConstraint("voucher_type in ('sales_invoice','sales_estimate','sales_recurring')",
                           name='ck_attachment_voucher'),
        sa.CheckConstraint('(removed_at is null) = (removed_by is null)', name='ck_attachment_removed_pair'),
    )
    op.create_index('ix_attachment_document', 'attachment', ['company_id', 'voucher_type', 'voucher_id'])
    op.create_index('ix_attachment_operation_key', 'attachment', ['company_id', 'operation_key'])
    op.create_index('uq_attachment_document_file', 'attachment',
                    ['company_id', 'voucher_type', 'voucher_id', 'file_id'], unique=True,
                    postgresql_where=text('removed_at IS NULL'))
    op.drop_constraint('ck_file_object_media_type', 'file_object', type_='check')
    op.create_check_constraint('ck_file_object_media_type', 'file_object', f'media_type in ({MEDIA_TYPES})')


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
