"""the currency rate table: one rate per currency, company and day

Revision ID: currency_0001
Revises: (base of the currency branch)
Data class: schema

The base of the currency plugin's branch: its own base, no depends_on; the
engine checks that the books' core revision is at or after the manifest's
(0026). Composite company key, the rate's currency through the currency
table, the day unique per company and currency. The rate is canonical
decimal text, positive, at most eight places. A later card for the same
triple replaces the row (the runtime role may update the rate only).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate8_check

revision = 'currency_0001'
down_revision = None
branch_labels = ('currency',)
depends_on = None
creates = ('currency_rate',)


def upgrade() -> None:
    op.create_table('currency_rate',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('rate_date', sa.Date(), nullable=False),
        sa.Column('rate', sa.String(length=40), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.UniqueConstraint('company_id', 'id', name='uq_currency_rate_company_id'),
        sa.UniqueConstraint('company_id', 'currency', 'rate_date', name='uq_currency_rate_day'),
        sa.CheckConstraint(rate8_check('rate'), name='ck_currency_rate_rate'),
    )


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
