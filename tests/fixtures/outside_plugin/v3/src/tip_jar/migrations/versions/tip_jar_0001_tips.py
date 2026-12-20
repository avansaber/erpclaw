"""the tip_jar_tip table, to the core books rules

Revision ID: tip_jar_0001
Revises: (base of the tip_jar branch)
Data class: schema

The base of the tip jar plugin's branch: its own base, no depends_on; the
engine checks that the books' core revision is at or after the manifest's.
Composite company keys on every reference, the number unique per company;
a tip's amount is its posting's, so the table holds no money column. The
downgrade drops the table: the contract kit runs the branch down and up on
throwaway books, while the books update never runs it.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tip_jar_0001'
down_revision = None
branch_labels = ('tip_jar',)
depends_on = None
creates = ('tip_jar_tip',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table('tip_jar_tip',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('received_on', sa.Date(), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('income_id', sa.String(length=36), nullable=False),
        sa.Column('thanked', sa.Boolean(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_tip_jar_tip_account'),
        sa.ForeignKeyConstraint(['company_id', 'income_id'], ['account.company_id', 'account.id'],
                                name='fk_tip_jar_tip_income'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tip_jar_tip_company_id'),
        sa.UniqueConstraint('company_id', 'number', name='uq_tip_jar_tip_number'),
        sa.UniqueConstraint('operation_key', name='uq_tip_jar_tip_operation_key'),
    )


def downgrade() -> None:
    op.drop_table('tip_jar_tip')
