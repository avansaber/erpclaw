"""the tax rate store: one dated row per tax version, and one row per customer's exemption

Revision ID: tax_0001
Revises: (base of the tax branch)
Create Date: 2026-11-17
Data class: schema

The base of the tax plugin's branch:
its own base, no depends_on; the engine checks that the books' core revision
is at or after the manifest's (0026). A tax keeps every dated version of its
rate (unique per company, name and start date); each tax holds one liability
account under Liabilities. No immutable triggers: rate rows change (edits,
deactivation). No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tax_0001'
down_revision = None
branch_labels = ('tax',)
depends_on = None
creates = ('tax_rate', 'tax_exempt_party')

RATE_SHAPE = "rate ~ '^(0|[1-9][0-9]*)(\\.[0-9]{1,3})?$' AND rate::numeric BETWEEN 0 AND 100"
FIXED_SHAPE = "fixed_amount ~ '^(0|[1-9][0-9]*)(\\.[0-9]+)?$'"


def _tables() -> None:
    op.create_table('tax_rate',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('type', sa.String(length=8), nullable=False),
        sa.Column('rate', sa.Text(), nullable=True),
        sa.Column('fixed_amount', sa.Text(), nullable=True),
        sa.Column('price_included', sa.Boolean(), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=True),
        sa.Column('end_date', sa.Date(), nullable=True),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('liability_account_id', sa.String(length=36), nullable=False),
        sa.Column('source', sa.Text(), nullable=True),
        sa.Column('checked_on', sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id'], name='fk_tax_rate_company'),
        sa.ForeignKeyConstraint(['company_id', 'liability_account_id'], ['account.company_id', 'account.id'],
                                name='fk_tax_rate_liability_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tax_rate_company_id'),
        sa.UniqueConstraint('company_id', 'name', 'start_date', name='uq_tax_rate_version'),
        sa.CheckConstraint('char_length(name) BETWEEN 1 AND 60', name='ck_tax_rate_name'),
        sa.CheckConstraint("kind in ('sale','purchase','both')", name='ck_tax_rate_kind'),
        sa.CheckConstraint("type in ('percent','fixed')", name='ck_tax_rate_type'),
        sa.CheckConstraint("(type = 'percent') = (rate IS NOT NULL)", name='ck_tax_rate_percent_value'),
        sa.CheckConstraint("(type = 'fixed') = (fixed_amount IS NOT NULL)", name='ck_tax_rate_fixed_value'),
        sa.CheckConstraint(f'rate IS NULL OR ({RATE_SHAPE})', name='ck_tax_rate_rate'),
        sa.CheckConstraint(f'fixed_amount IS NULL OR ({FIXED_SHAPE})', name='ck_tax_rate_fixed'),
        sa.CheckConstraint('end_date IS NULL OR start_date IS NULL OR end_date >= start_date',
                           name='ck_tax_rate_dates'),
    )
    op.create_table('tax_exempt_party',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('exempt', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id'], name='fk_tax_exempt_party_company'),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_tax_exempt_party_customer'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tax_exempt_party_company_id'),
        sa.UniqueConstraint('company_id', 'customer_id', name='uq_tax_exempt_party_customer'),
    )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    _tables()


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
