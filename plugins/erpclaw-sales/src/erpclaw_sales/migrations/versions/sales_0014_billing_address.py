"""A customer's billing address for the documents.

Revision ID: sales_0014
Revises: sales_0013
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_customer_address`: one row per customer with a billing address
  (address lines, city, postcode, country), set by `set_billing_address`.
  Unique (company, customer): a second approval never makes a duplicate.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0014'
down_revision = 'sales_0013'
branch_labels = None
depends_on = None
creates = ('sales_customer_address',)


def _require_postgresql(bind) -> None:
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")


def upgrade() -> None:
    bind = op.get_bind()
    _require_postgresql(bind)
    op.create_table(
        'sales_customer_address',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('address_line1', sa.String(length=200), nullable=True),
        sa.Column('address_line2', sa.String(length=200), nullable=True),
        sa.Column('city', sa.String(length=100), nullable=True),
        sa.Column('postcode', sa.String(length=20), nullable=True),
        sa.Column('country', sa.String(length=2), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_sales_customer_address_customer'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_customer_address_company_id'),
        sa.UniqueConstraint('company_id', 'customer_id', name='uq_sales_customer_address_customer'),
    )
