"""One person's approval of an outside app's exact files in these books.

Revision ID: 0050
Revises: 0049
Data class: schema

What it changes:
- `app_approval`: the distribution, name and version approved, the manifest
  and files digests the approval binds, the signing statement's signature id
  (empty when the app carries no signature), who approved, when, and the
  card that approved it. No table means no outside approvals.
Its downgrade drops the empty table; it refuses while an approval stands,
so no approval is lost without a word.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = '0050'
down_revision = '0049'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'app_approval',
        sa.Column('distribution', sa.String(length=120), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('version', sa.String(length=40), nullable=False),
        sa.Column('manifest_digest', sa.String(length=64), nullable=False),
        sa.Column('files_digest', sa.String(length=64), nullable=False),
        sa.Column('signature_id', sa.String(length=64), nullable=False),
        sa.Column('approver', sa.String(length=100), nullable=False),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('card_key', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('distribution', 'name', 'version', 'manifest_digest', 'files_digest',
                                'signature_id', name='pk_app_approval'),
        sa.CheckConstraint("manifest_digest ~ '^[0-9a-f]{64}$'", name='ck_app_approval_manifest_digest'),
        sa.CheckConstraint("files_digest ~ '^[0-9a-f]{64}$'", name='ck_app_approval_files_digest'),
        sa.CheckConstraint("char_length(signature_id) in (0, 64)", name='ck_app_approval_signature_id'),
    )


def downgrade() -> None:
    held = op.get_bind().execute(text("SELECT 1 FROM app_approval LIMIT 1")).first()
    if held is not None:
        raise RuntimeError("an app_approval row stands; this downgrade would lose an approval")
    op.drop_table('app_approval')
