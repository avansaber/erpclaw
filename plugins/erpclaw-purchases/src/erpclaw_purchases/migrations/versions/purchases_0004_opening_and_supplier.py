"""Origin fields on the bill; tags on the line; the supplier bank and profile tables.

Revision ID: purchases_0004
Revises: purchases_0003
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_bill` gains `original_date` (nullable), `old_number`
  (nullable), `opening` (false for every row so far) and `made_by`
  (nullable): a document brought in from earlier books keeps its own
  date, its old number and its origin there. The due date stays the
  document's own and may be before the bill date; no check forbids that.
- `purchase_bill_line` gains `dimension_set_id` (nullable, the line's
  tags in the core tag store).
- `supplier_bank` (label, account name, number, IBAN, BIC) and
  `supplier_profile` (type, note), each keyed by company and supplier.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'purchases_0004'
down_revision = 'purchases_0003'
branch_labels = None
depends_on = None
creates = ('supplier_bank', 'supplier_profile')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.add_column("purchase_bill", sa.Column("original_date", sa.Date(), nullable=True))
    op.add_column("purchase_bill", sa.Column("old_number", sa.Text(), nullable=True))
    op.add_column("purchase_bill", sa.Column("opening", sa.Boolean(), nullable=False,
                                             server_default=sa.false()))
    op.add_column("purchase_bill", sa.Column("made_by", sa.Text(), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("dimension_set_id", sa.String(length=36), nullable=True))
    op.create_foreign_key("fk_purchase_bill_line_dimension_set", "purchase_bill_line", "dimension_set",
                          ["company_id", "dimension_set_id"], ["company_id", "id"])
    op.create_table(
        'supplier_bank',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('label', sa.String(length=60), nullable=True),
        sa.Column('account_name', sa.String(length=200), nullable=True),
        sa.Column('number', sa.String(length=60), nullable=True),
        sa.Column('iban', sa.String(length=34), nullable=True),
        sa.Column('bic', sa.String(length=11), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_supplier_bank_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_supplier_bank_company_id'),
        sa.UniqueConstraint('company_id', 'supplier_id', 'label', name='uq_supplier_bank_label'),
    )
    op.create_table(
        'supplier_profile',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('type', sa.String(length=40), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_supplier_profile_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_supplier_profile_company_id'),
        sa.UniqueConstraint('company_id', 'supplier_id', name='uq_supplier_profile_supplier'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
