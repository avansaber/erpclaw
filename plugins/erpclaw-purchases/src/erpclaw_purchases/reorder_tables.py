"""Reorder levels owned by the purchases plugin.

Each row holds the point at which an item in one warehouse needs
reordering, how much to order, and the optional settings: a maximum,
an order multiple, a demand window with its factor, and a preferred
supplier. The warehouse id is kept as text; this plugin holds no key
to a stock table. Quantities are canonical decimal text of at most
four places and never money. Rows are never changed once written.
"""
from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String,
                        Table, UniqueConstraint)

from erpclaw_core.db import metadata

_QTY = r"^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$"


def _qty_shape(column: str) -> str:
    return f"{column} ~ '{_QTY}'"


purchase_reorder_level = Table(
    "purchase_reorder_level", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("level", String(40), nullable=False),
    Column("reorder_qty", String(40), nullable=False),
    Column("max_qty", String(40), nullable=True),
    Column("multiple", String(40), nullable=True),
    Column("demand_days", Integer, nullable=True),
    Column("demand_factor", Integer, nullable=False, server_default="100"),
    Column("supplier_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_purchase_reorder_level_item"),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_purchase_reorder_level_supplier"),
    UniqueConstraint("company_id", "id", name="uq_purchase_reorder_level_company_id"),
    UniqueConstraint("company_id", "item_id", "warehouse_id", name="uq_purchase_reorder_level_pair"),
    UniqueConstraint("operation_key", name="uq_purchase_reorder_level_operation_key"),
    CheckConstraint(_qty_shape("level"), name="ck_purchase_reorder_level_level_shape"),
    CheckConstraint("level::numeric >= 0", name="ck_purchase_reorder_level_level_range"),
    CheckConstraint(_qty_shape("reorder_qty"), name="ck_purchase_reorder_level_reorder_qty_shape"),
    CheckConstraint("reorder_qty::numeric > 0", name="ck_purchase_reorder_level_reorder_qty_range"),
    CheckConstraint(_qty_shape("max_qty"), name="ck_purchase_reorder_level_max_qty_shape"),
    CheckConstraint("max_qty IS NULL OR max_qty::numeric >= level::numeric",
                    name="ck_purchase_reorder_level_max_qty_range"),
    CheckConstraint(_qty_shape("multiple"), name="ck_purchase_reorder_level_multiple_shape"),
    CheckConstraint("multiple IS NULL OR multiple::numeric > 0",
                    name="ck_purchase_reorder_level_multiple_range"),
    CheckConstraint("demand_days BETWEEN 1 AND 366", name="ck_purchase_reorder_level_demand_days"),
    CheckConstraint("demand_factor > 0", name="ck_purchase_reorder_level_demand_factor"),
)

TABLES = (purchase_reorder_level,)
