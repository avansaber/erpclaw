"""Tags on the expense, in the core tag store.

Revision ID: expenses_0002
Revises: expenses_0001
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_expense` gains `dimension_set_id` (nullable, the
  expense's tags in the core tag store).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'expenses_0002'
down_revision = 'expenses_0001'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("purchase_expense", sa.Column("dimension_set_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_purchase_expense_dimension_set", "purchase_expense", "dimension_set",
                          ["company_id", "dimension_set_id"], ["company_id", "id"])


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
