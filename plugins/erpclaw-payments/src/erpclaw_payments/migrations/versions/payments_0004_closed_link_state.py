"""a pay link may be closed by its own card

Revision ID: payments_0004
Revises: payments_0003
Create Date: 2026-12-12
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `pay_link`'s state check takes one more state, `closed`: a link the owner closed with close_pay_link, which Stripe
  confirmed switched off. The books make no more use of it, and a payment Stripe still sends for it waits for the
  owner's check. No row changes.
No downgrade: it holds books.
"""
from alembic import op

revision = 'payments_0004'
down_revision = 'payments_0003'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.drop_constraint('ck_pay_link_state', 'pay_link', type_='check')
    op.create_check_constraint(
        'ck_pay_link_state', 'pay_link', "state in ('unknown','made','paid','off','failed','closed')")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
