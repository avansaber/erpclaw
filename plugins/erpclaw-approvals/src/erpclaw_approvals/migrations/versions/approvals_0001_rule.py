"""the approval_rule table: one row per approval rule

Revision ID: approvals_0001
Revises: (base of the approvals branch)
Data class: schema

The base of the approvals app's branch: its own base, no depends_on; the engine checks that the books' core
revision is at or after the manifest's. Old books record the app switched off; this branch runs when it is switched
on. One rule per company, document, from amount and person it applies to (empty, for everyone, counts as one
value). The from amount is exact decimal text with a check. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'approvals_0001'
down_revision = None
branch_labels = ('approvals',)
depends_on = None
creates = ('approval_rule',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table('approval_rule',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('document', sa.String(length=100), nullable=False),
        sa.Column('from_amount', sa.Text(), nullable=False),
        sa.Column('approver_id', sa.String(length=36), nullable=False),
        sa.Column('applies_to_id', sa.String(length=36), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['approver_id'], ['principal.id']),
        sa.UniqueConstraint('company_id', 'document', 'from_amount', 'applies_to_id', name='uq_approval_rule_band'),
        sa.UniqueConstraint('operation_key', name='uq_approval_rule_operation_key'),
        sa.CheckConstraint(r"from_amount ~ '^(0|[1-9][0-9]*)(\.[0-9]+)?$'", name='ck_approval_rule_from_amount'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
