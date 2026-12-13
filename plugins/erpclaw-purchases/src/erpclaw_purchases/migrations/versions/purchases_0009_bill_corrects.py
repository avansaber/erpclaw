"""A bill names the cancelled bill it corrects.

Revision ID: purchases_0009
Revises: purchases_0008
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_bill` gains `corrects_bill_id` (nullable), written once at
  insert: the cancelled bill of the same company this bill corrects, through
  a key to `purchase_bill (company_id, id)`.
- A unique index where it is not null: each cancelled bill is corrected
  once, by a draft or a submitted bill.
Existing bills correct nothing, so no row changes. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'purchases_0009'
down_revision = 'purchases_0008'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("purchase_bill", sa.Column("corrects_bill_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_purchase_bill_corrects", "purchase_bill", "purchase_bill",
                          ["company_id", "corrects_bill_id"], ["company_id", "id"])
    op.create_index("uq_purchase_bill_corrects", "purchase_bill", ["company_id", "corrects_bill_id"],
                    unique=True, postgresql_where=sa.text("corrects_bill_id IS NOT NULL"))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
