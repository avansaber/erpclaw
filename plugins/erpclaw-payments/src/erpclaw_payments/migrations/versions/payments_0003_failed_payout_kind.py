"""a staged finding may be a posted payout that failed, to reverse

Revision ID: payments_0003
Revises: payments_0002
Create Date: 2026-12-12
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `pay_finding`'s kind check takes one more kind, `payout_failed`: a payout that posted and that Stripe then shows
  failed or canceled. The check stages it again under that kind, and the results card reverses its transfer. No
  row changes.
No downgrade: it holds books.
"""
from alembic import op

revision = 'payments_0003'
down_revision = 'payments_0002'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.drop_constraint('ck_pay_finding_kind', 'pay_finding', type_='check')
    op.create_check_constraint(
        'ck_pay_finding_kind', 'pay_finding',
        "kind in ('paid','refund','dispute_opened','dispute_lost','payout','payout_failed')")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
