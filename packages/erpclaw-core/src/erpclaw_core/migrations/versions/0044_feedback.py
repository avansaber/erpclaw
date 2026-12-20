"""The feedback switch and the saved feedback; the feedback file's type for the feedback voucher only.

Revision ID: 0044
Revises: 0043
Data class: schema

What it changes:
- `feedback_consent`: a company's feedback switch, live or withdrawn, with the approval that switched it on; at most
  one live record per company. No record means feedback is off, so every existing company starts with it off.
- `feedback_answer`: one piece of feedback with its date, under the consent live when it was saved.
- `file_object.media_type`: also the feedback file's JSON text, only for the `feedback` voucher; every other
  document keeps PDF, PNG or JPEG.
Downgrade: refused while a feedback consent record exists (every feedback answer and feedback file needs one, so
none would be lost); else the two tables go and the file type rule is 0036's again.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = '0044'
down_revision = '0043'
branch_labels = None
depends_on = None

MEDIA_TYPES = "'application/pdf','image/png','image/jpeg'"  # written out, as revision 0036 wrote them


def upgrade() -> None:
    op.create_table(
        'feedback_consent',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('wording_version', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('consented_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('consented_by', sa.String(length=100), nullable=False),
        sa.Column('approval_id', sa.String(length=36),
                  sa.ForeignKey('approval.id', name='fk_feedback_consent_approval'), nullable=False),
        sa.Column('withdrawn_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('withdrawn_by', sa.String(length=100), nullable=True),
        sa.Column('withdrawn_key', sa.String(length=36), nullable=True),
        sa.CheckConstraint("status in ('live','withdrawn')", name='ck_feedback_consent_status'),
        sa.CheckConstraint("(status = 'withdrawn') = (withdrawn_at is not null AND withdrawn_by is not null "
                           "AND withdrawn_key is not null)", name='ck_feedback_consent_withdrawn'),
    )
    op.create_index('uq_feedback_consent_live', 'feedback_consent', ['company_id'], unique=True,
                    postgresql_where=text("status = 'live'"))
    op.create_table(
        'feedback_answer',
        sa.Column('id', sa.String(length=36), primary_key=True),
        sa.Column('company_id', sa.String(length=36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('consent_id', sa.String(length=36),
                  sa.ForeignKey('feedback_consent.id', name='fk_feedback_answer_consent'), nullable=False),
        sa.Column('answered_on', sa.Date(), nullable=False),
        sa.Column('answer', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_feedback_answer_consent', 'feedback_answer', ['company_id', 'consent_id'])
    op.drop_constraint('ck_file_object_media_type', 'file_object', type_='check')
    op.create_check_constraint(
        'ck_file_object_media_type', 'file_object',
        f"media_type in ({MEDIA_TYPES}) OR (media_type = 'application/json' AND voucher_type = 'feedback')")


def downgrade() -> None:
    if op.get_bind().execute(text("SELECT 1 FROM feedback_consent LIMIT 1")).first() is not None:
        raise RuntimeError("feedback was switched on in these books; this downgrade would lose it")
    op.drop_constraint('ck_file_object_media_type', 'file_object', type_='check')
    op.create_check_constraint('ck_file_object_media_type', 'file_object', f'media_type in ({MEDIA_TYPES})')
    op.drop_index('ix_feedback_answer_consent', table_name='feedback_answer')
    op.drop_table('feedback_answer')
    op.drop_index('uq_feedback_consent_live', table_name='feedback_consent')
    op.drop_table('feedback_consent')
