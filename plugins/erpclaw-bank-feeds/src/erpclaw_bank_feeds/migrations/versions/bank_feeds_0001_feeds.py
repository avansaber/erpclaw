"""the connection, the account map and the staged lines

Revision ID: bank_feeds_0001
Revises: (base of the bank_feeds branch)
Create Date: 2026-12-01
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `feed_connection`: one row per set of books (the label, the state, the
  company day of the last fetch, the day's fetch budget with at most 4
  fetches, when the last fetch ran, and the newest final line seen).
- `feed_account_map`: one row per provider account (the provider's account
  id, the account's name as the provider gives it, the currency, and the
  bank account, empty until the bind card names it).
- `feed_staged_line`: one row per fetched final line (the provider's
  account and line ids, the date, the signed amount, the description, the
  state, where it went, and when it was fetched). Unique on
  (connection, account, line id): a provider line id is never reused in an
  account. Pending lines are never stored.
The base of the bank_feeds plugin's branch: its own base, no depends_on; the
engine checks that the books' core revision is at or after the manifest's
(0001, which gives account its company key). No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = 'bank_feeds_0001'
down_revision = None
branch_labels = ('bank_feeds',)
depends_on = None
creates = ('feed_connection', 'feed_account_map', 'feed_staged_line')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'feed_connection',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('label', sa.String(length=60), nullable=False),
        sa.Column('state', sa.String(length=8), nullable=False, server_default='active'),
        sa.Column('fetch_day', sa.Date(), nullable=True),
        sa.Column('fetches', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_fetch_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('newest_posted', sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.UniqueConstraint('company_id', 'id', name='uq_feed_connection_company_id'),
        sa.UniqueConstraint('company_id', name='uq_feed_connection_company'),
        sa.UniqueConstraint('company_id', 'label', name='uq_feed_connection_label'),
        sa.CheckConstraint("state in ('active','disabled')", name='ck_feed_connection_state'),
        sa.CheckConstraint('fetches between 0 and 4', name='ck_feed_connection_fetches'),
    )
    op.create_table(
        'feed_account_map',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('connection_id', sa.String(length=36), nullable=False),
        sa.Column('provider_account_id', sa.String(length=200), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('bank_account_id', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'connection_id'],
                                ['feed_connection.company_id', 'feed_connection.id'],
                                name='fk_feed_account_map_connection'),
        sa.ForeignKeyConstraint(['company_id', 'bank_account_id'], ['account.company_id', 'account.id'],
                                name='fk_feed_account_map_account'),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.UniqueConstraint('company_id', 'id', name='uq_feed_account_map_company_id'),
        sa.UniqueConstraint('connection_id', 'provider_account_id',
                            name='uq_feed_account_map_provider_account'),
    )
    op.create_table(
        'feed_staged_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('connection_id', sa.String(length=36), nullable=False),
        sa.Column('provider_account_id', sa.String(length=200), nullable=False),
        sa.Column('provider_line_id', sa.String(length=200), nullable=False),
        sa.Column('line_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('description', sa.String(length=500), nullable=False),
        sa.Column('state', sa.String(length=8), nullable=False, server_default='staged'),
        sa.Column('statement_name', sa.String(length=200), nullable=True),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'connection_id'],
                                ['feed_connection.company_id', 'feed_connection.id'],
                                name='fk_feed_staged_line_connection'),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.UniqueConstraint('company_id', 'id', name='uq_feed_staged_line_company_id'),
        sa.UniqueConstraint('connection_id', 'provider_account_id', 'provider_line_id',
                            name='uq_feed_staged_line_provider_line'),
        sa.CheckConstraint("state in ('staged','imported','skipped')", name='ck_feed_staged_line_state'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_feed_staged_line_amount_scale'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
