"""Tag kinds and values on ledger lines.

Revision ID: 0031
Revises: 0030
Data class: schema

Creates dimension_type and dimension_value; drops ck_entry_no_dimension_v30 so a tagged line may name its set; adds
ix_ledger_entry_dimension on (company_id, dimension_set_id) for tag-filtered reads.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0031'
down_revision = '0030'
branch_labels = None
depends_on = None
creates = ('dimension_type', 'dimension_value')


def upgrade() -> None:
    op.create_table('dimension_type',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('company_id', sa.String(36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('name', sa.String(40), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('company_id', 'id', name='uq_dimension_type_company_id'),
        sa.UniqueConstraint('company_id', 'name', name='uq_dimension_type_name'))
    op.create_table('dimension_value',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('company_id', sa.String(36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('type_id', sa.String(36), nullable=False),
        sa.Column('name', sa.String(40), nullable=False),
        sa.Column('frozen', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['company_id', 'type_id'], ['dimension_type.company_id', 'dimension_type.id'],
                                name='fk_dimension_value_type'),
        sa.UniqueConstraint('company_id', 'id', name='uq_dimension_value_company_id'),
        sa.UniqueConstraint('company_id', 'type_id', 'name', name='uq_dimension_value_name'))
    op.drop_constraint('ck_entry_no_dimension_v30', 'ledger_entry', type_='check')
    op.create_index('ix_ledger_entry_dimension', 'ledger_entry', ['company_id', 'dimension_set_id'])


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
