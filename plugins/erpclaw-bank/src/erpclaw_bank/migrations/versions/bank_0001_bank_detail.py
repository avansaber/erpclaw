"""the bank detail table, to the core books rules

Revision ID: bank_0001
Revises: (base of the bank branch)
Create Date: 2026-11-17
Data class: schema

The base of the bank plugin's branch: its own base, no depends_on; the engine
checks that the books' core revision is at or after the manifest's (0001,
which gives account its company key). Composite company key on the account
reference; one GL account serves at most one bank account; one live use of an
IBAN per company. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'bank_0001'
down_revision = None
branch_labels = ('bank',)
depends_on = None
creates = ('bank_account_detail',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'bank_account_detail',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('bank_name', sa.String(length=200), nullable=True),
        sa.Column('account_no', sa.String(length=60), nullable=True),
        sa.Column('iban_compact', sa.String(length=34), nullable=True),
        sa.Column('iban_display', sa.String(length=50), nullable=True),
        sa.Column('is_default', sa.Boolean(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_bank_account_detail_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_account_detail_company_id'),
        sa.UniqueConstraint('company_id', 'account_id', name='uq_bank_account_detail_account'),
        sa.UniqueConstraint('company_id', 'iban_compact', name='uq_bank_account_detail_iban'),
        sa.UniqueConstraint('operation_key', name='uq_bank_account_detail_operation_key'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
