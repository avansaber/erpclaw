"""The company profile: address, contact and tax number for the documents.

Revision ID: 0039
Revises: 0038
Data class: schema

What it changes:
- `company` gains eight nullable columns: `address_line1`, `address_line2`,
  `city`, `postcode`, `country` (ISO 3166-1 alpha-2, e.g. US), `email`,
  `phone` and `tax_number`. All null until `set_company_profile` sets them;
  the invoice PDF prints only the company name until then. The page size
  follows the country (Letter for US, A4 elsewhere).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0039'
down_revision = '0038'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('company', sa.Column('address_line1', sa.String(200), nullable=True))
    op.add_column('company', sa.Column('address_line2', sa.String(200), nullable=True))
    op.add_column('company', sa.Column('city', sa.String(100), nullable=True))
    op.add_column('company', sa.Column('postcode', sa.String(20), nullable=True))
    op.add_column('company', sa.Column('country', sa.String(2), nullable=True))
    op.add_column('company', sa.Column('email', sa.String(200), nullable=True))
    op.add_column('company', sa.Column('phone', sa.String(40), nullable=True))
    op.add_column('company', sa.Column('tax_number', sa.String(60), nullable=True))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
