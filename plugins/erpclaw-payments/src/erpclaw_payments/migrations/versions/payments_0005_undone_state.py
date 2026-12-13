"""a posted finding whose document was undone reads undone

Revision ID: payments_0005
Revises: payments_0004
Create Date: 2026-12-12
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `pay_finding`'s state check takes one more state, `undone`: a row that posted, whose payment, refund or
  transfer the owner then undid. The row keeps its posting reference; it never posts again and no card counts it.
  No row changes: a row posted before this revision whose document was undone already stays as it is.
No downgrade: it holds books.
"""
from alembic import op

revision = 'payments_0005'
down_revision = 'payments_0004'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.drop_constraint('ck_pay_finding_state', 'pay_finding', type_='check')
    op.create_check_constraint('ck_pay_finding_state', 'pay_finding', "state in ('staged','posted','closed','undone')")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
