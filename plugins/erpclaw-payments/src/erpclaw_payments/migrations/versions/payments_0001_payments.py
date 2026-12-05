"""payments settings, links, poll state and staged findings

Revision ID: payments_0001
Revises: (base of the payments branch)
Create Date: 2026-12-01
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `pay_setting`: one row per company and provider (the clearing account, the
  payout account and the test-host switch of that provider).
- `pay_link`: one row per approved link operation (the invoice number, the
  customer, the amount, the idempotency key, the provider's link id and url,
  the link state). One live link per invoice: a partial unique index on
  (company, invoice number) where the state is unknown or made, so a new link
  may follow a paid, switched-off or failed one.
- `pay_provider_state`: one row per company, provider and resource (the poll's
  cursor, the last complete read and the last balance by currency).
- `pay_finding`: one staged provider event per company, provider and object
  id (a payment, refund, dispute or payout with its amounts and state).
Link money is plain text with the currency's scale check and a positive check,
never a money column, since making a link posts nothing. Finding money carries
the currency's scale check. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'payments_0001'
down_revision = None
branch_labels = ('payments',)
depends_on = None
creates = ('pay_setting', 'pay_link', 'pay_provider_state', 'pay_finding')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'pay_setting',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('provider', sa.String(length=10), nullable=False),
        sa.Column('clearing_account_id', sa.String(length=36), nullable=False),
        sa.Column('payout_account_id', sa.String(length=36), nullable=True),
        sa.Column('sandbox', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('set_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'clearing_account_id'], ['account.company_id', 'account.id'],
                                name='fk_pay_setting_clearing_account'),
        sa.ForeignKeyConstraint(['company_id', 'payout_account_id'], ['account.company_id', 'account.id'],
                                name='fk_pay_setting_payout_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_pay_setting_company_id'),
        sa.UniqueConstraint('company_id', 'provider', name='uq_pay_setting_provider'),
        sa.CheckConstraint("provider in ('stripe','paypal')", name='ck_pay_setting_provider'),
    )
    op.create_table(
        'pay_link',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('provider', sa.String(length=10), nullable=False),
        sa.Column('invoice_number', sa.String(length=40), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('idempotency_key', sa.String(length=80), nullable=False),
        sa.Column('provider_link_id', sa.String(length=200), nullable=True),
        sa.Column('url', sa.String(length=2048), nullable=True),
        sa.Column('state', sa.String(length=8), nullable=False),
        sa.Column('off_confirmed', sa.Boolean(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('changed_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_pay_link_customer'),
        sa.UniqueConstraint('company_id', 'id', name='uq_pay_link_company_id'),
        sa.UniqueConstraint('idempotency_key', name='uq_pay_link_idempotency_key'),
        sa.UniqueConstraint('company_id', 'provider', 'provider_link_id', name='uq_pay_link_provider_link'),
        sa.CheckConstraint("provider in ('stripe','paypal')", name='ck_pay_link_provider'),
        sa.CheckConstraint("state in ('unknown','made','paid','off','failed')", name='ck_pay_link_state'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_pay_link_amount_scale'),
        sa.CheckConstraint(sign_check('amount', 'positive'), name='ck_pay_link_amount_sign'),
        sa.CheckConstraint("(url IS NULL OR url LIKE 'https://%')", name='ck_pay_link_url_https'),
        sa.CheckConstraint("(state = 'off' AND off_confirmed IS NOT NULL) OR "
                           "(state <> 'off' AND off_confirmed IS NULL)", name='ck_pay_link_off_confirmed'),
    )
    op.create_index('uq_pay_link_live_invoice', 'pay_link', ['company_id', 'invoice_number'], unique=True,
                    postgresql_where=sa.text("state in ('unknown','made')"))
    op.create_table(
        'pay_provider_state',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('provider', sa.String(length=10), nullable=False),
        sa.Column('resource', sa.String(length=30), nullable=False),
        sa.Column('cursor', sa.String(length=200), nullable=True),
        sa.Column('complete_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('balance_json', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.UniqueConstraint('company_id', 'id', name='uq_pay_provider_state_company_id'),
        sa.UniqueConstraint('company_id', 'provider', 'resource', name='uq_pay_provider_state_resource'),
        sa.CheckConstraint("provider in ('stripe','paypal')", name='ck_pay_provider_state_provider'),
    )
    op.create_table(
        'pay_finding',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('provider', sa.String(length=10), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('object_id', sa.String(length=200), nullable=False),
        sa.Column('charge_id', sa.String(length=200), nullable=True),
        sa.Column('link_id', sa.String(length=36), nullable=True),
        sa.Column('invoice_number', sa.String(length=40), nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('fee', sa.String(length=40), nullable=True),
        sa.Column('occurred_on', sa.Date(), nullable=False),
        sa.Column('arrival_on', sa.Date(), nullable=True),
        sa.Column('state', sa.String(length=8), nullable=False),
        sa.Column('posted_ref', sa.String(length=60), nullable=True),
        sa.Column('staged_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('posted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'link_id'], ['pay_link.company_id', 'pay_link.id'],
                                name='fk_pay_finding_link'),
        sa.UniqueConstraint('company_id', 'id', name='uq_pay_finding_company_id'),
        sa.UniqueConstraint('company_id', 'provider', 'object_id', name='uq_pay_finding_object'),
        sa.CheckConstraint("provider in ('stripe','paypal')", name='ck_pay_finding_provider'),
        sa.CheckConstraint("kind in ('paid','refund','dispute_opened','dispute_lost','payout')",
                           name='ck_pay_finding_kind'),
        sa.CheckConstraint("state in ('staged','posted','closed')", name='ck_pay_finding_state'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_pay_finding_amount_scale'),
        sa.CheckConstraint(scale_check('fee', 'currency'), name='ck_pay_finding_fee_scale'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
