"""Origin fields on the invoice; tags, an account and a note on the line.

Revision ID: sales_0015
Revises: sales_0014
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_invoice` gains `original_date` (nullable), `old_number`
  (nullable), `opening` (false for every row so far) and `made_by`
  (nullable): a document brought in from earlier books keeps its own
  date, its old number and its origin there. The due date stays the
  document's own and may be before the posting date; no check forbids that.
- `sales_invoice_line` gains `dimension_set_id` (nullable, the line's
  tags in the core tag store), `account_id` (nullable, for a line with
  no item) and `note` (nullable); `item_id` becomes nullable, with one
  check: a line has an item or an account. Every line so far has an
  item, so they all pass.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sales_0015'
down_revision = 'sales_0014'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("sales_invoice", sa.Column("original_date", sa.Date(), nullable=True))
    op.add_column("sales_invoice", sa.Column("old_number", sa.Text(), nullable=True))
    op.add_column("sales_invoice", sa.Column("opening", sa.Boolean(), nullable=False,
                                             server_default=sa.false()))
    op.add_column("sales_invoice", sa.Column("made_by", sa.Text(), nullable=True))
    op.add_column("sales_invoice_line", sa.Column("dimension_set_id", sa.String(length=36), nullable=True))
    op.add_column("sales_invoice_line", sa.Column("account_id", sa.String(length=36), nullable=True))
    op.add_column("sales_invoice_line", sa.Column("note", sa.Text(), nullable=True))
    op.create_foreign_key("fk_sales_invoice_line_dimension_set", "sales_invoice_line", "dimension_set",
                          ["company_id", "dimension_set_id"], ["company_id", "id"])
    op.create_foreign_key("fk_sales_invoice_line_account", "sales_invoice_line", "account",
                          ["company_id", "account_id"], ["company_id", "id"])
    op.alter_column("sales_invoice_line", "item_id", existing_type=sa.String(length=36), nullable=True)
    op.create_check_constraint("ck_sales_invoice_line_item_or_account", "sales_invoice_line",
                               "item_id IS NOT NULL OR account_id IS NOT NULL")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
