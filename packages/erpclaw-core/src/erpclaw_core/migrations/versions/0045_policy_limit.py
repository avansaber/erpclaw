"""The owner's posting limit.

Revision ID: 0045
Revises: 0044
Data class: schema

What it changes:
- a new table `policy_limit`: one row per company, the owner's routine limit in the books' currency, who set it,
  when, and by which card. Books opened before it have no row, so every write asks as before.
Its downgrade drops the table; it refuses while a limit is set, so no limit is lost without a word.
"""
from alembic import op
import sqlalchemy as sa
from erpclaw_core.db import scale_check, sign_check

revision = '0045'
down_revision = '0044'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('policy_limit',
        sa.Column('company_id', sa.String(36), sa.ForeignKey('company.id'), primary_key=True),
        sa.Column('currency', sa.String(3), sa.ForeignKey('currency.code'), nullable=False),
        sa.Column('routine_limit', sa.String(40), nullable=False),
        sa.Column('set_by', sa.String(100), nullable=False),
        sa.Column('set_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('operation_key', sa.String(36), nullable=False),
        sa.CheckConstraint(scale_check('routine_limit', 'currency'), name='ck_policy_limit_routine_limit_scale'),
        sa.CheckConstraint(sign_check('routine_limit', 'not_negative'), name='ck_policy_limit_routine_limit_sign'))


def downgrade() -> None:
    # Refused while a posting limit is set (it would be lost); a Python guard, as the core revisions read with
    # op.get_bind(): the migration lint leaves a downgrade's refusal out by design.
    if op.get_bind().execute(sa.text("SELECT 1 FROM policy_limit LIMIT 1")).first() is not None:
        raise RuntimeError("a posting limit is set; this downgrade would lose it")
    op.drop_table('policy_limit')
