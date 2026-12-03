"""Reorder levels: one row for each item and warehouse.

Revision ID: purchases_0006
Revises: purchases_0005
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- One new table, `purchase_reorder_level`: the item (a company key),
  the warehouse id as text with no key to a stock table, the level
  and the order quantity with the optional maximum, multiple, demand
  window and factor, and the preferred supplier. Quantities are
  canonical decimal text and never money. One row per item and
  warehouse; the operation key is unique.
- The new table refuses update and delete, and no truncate.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'purchases_0006'
down_revision = 'purchases_0005'
branch_labels = None
depends_on = None
creates = ('purchase_reorder_level',)

_QTY = r"^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$"


def _qty_shape(column: str) -> str:
    return f"{column} ~ '{_QTY}'"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'purchase_reorder_level',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=False),
        sa.Column('warehouse_id', sa.String(length=36), nullable=False),
        sa.Column('level', sa.String(length=40), nullable=False),
        sa.Column('reorder_qty', sa.String(length=40), nullable=False),
        sa.Column('max_qty', sa.String(length=40), nullable=True),
        sa.Column('multiple', sa.String(length=40), nullable=True),
        sa.Column('demand_days', sa.Integer(), nullable=True),
        sa.Column('demand_factor', sa.Integer(), nullable=False, server_default='100'),
        sa.Column('supplier_id', sa.String(length=36), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=False),
        sa.Column('created_by', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'item_id'], ['item.company_id', 'item.id'],
                                name='fk_purchase_reorder_level_item'),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_purchase_reorder_level_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_reorder_level_company_id'),
        sa.UniqueConstraint('company_id', 'item_id', 'warehouse_id', name='uq_purchase_reorder_level_pair'),
        sa.UniqueConstraint('operation_key', name='uq_purchase_reorder_level_operation_key'),
        sa.CheckConstraint(_qty_shape('level'), name='ck_purchase_reorder_level_level_shape'),
        sa.CheckConstraint('level::numeric >= 0', name='ck_purchase_reorder_level_level_range'),
        sa.CheckConstraint(_qty_shape('reorder_qty'), name='ck_purchase_reorder_level_reorder_qty_shape'),
        sa.CheckConstraint('reorder_qty::numeric > 0', name='ck_purchase_reorder_level_reorder_qty_range'),
        sa.CheckConstraint(_qty_shape('max_qty'), name='ck_purchase_reorder_level_max_qty_shape'),
        sa.CheckConstraint('max_qty IS NULL OR max_qty::numeric >= level::numeric',
                           name='ck_purchase_reorder_level_max_qty_range'),
        sa.CheckConstraint(_qty_shape('multiple'), name='ck_purchase_reorder_level_multiple_shape'),
        sa.CheckConstraint('multiple IS NULL OR multiple::numeric > 0',
                           name='ck_purchase_reorder_level_multiple_range'),
        sa.CheckConstraint('demand_days BETWEEN 1 AND 366', name='ck_purchase_reorder_level_demand_days'),
        sa.CheckConstraint('demand_factor > 0', name='ck_purchase_reorder_level_demand_factor'),
    )
    op.execute("CREATE TRIGGER purchase_reorder_level_no_change BEFORE UPDATE OR DELETE "
               "ON purchase_reorder_level FOR EACH ROW EXECUTE FUNCTION erpclaw_purchases_refuse()")
    op.execute("CREATE TRIGGER purchase_reorder_level_no_truncate BEFORE TRUNCATE ON purchase_reorder_level "
               "FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_purchases_refuse()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
