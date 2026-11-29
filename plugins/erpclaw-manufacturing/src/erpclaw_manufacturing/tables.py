"""Append-only bills of materials and their operation keys."""
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Table, UniqueConstraint
from erpclaw_core.db import APPEND, metadata, rate_check

revision = Table(
    "mfg_bom_rev", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("finished_item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("rev_no", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "finished_item_id"], ["item.company_id", "item.id"]),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "finished_item_id", "rev_no"),
    CheckConstraint("rev_no > 0", name="mfg_bom_rev_rev_no_check"),
)
line = Table(
    "mfg_bom_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("rev_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("component_item_id", String(36), nullable=False),
    Column("qty", String(40), nullable=False),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    ForeignKeyConstraint(["company_id", "component_item_id"], ["item.company_id", "item.id"]),
    UniqueConstraint("rev_id", "line_no"), UniqueConstraint("rev_id", "component_item_id"),
    CheckConstraint("line_no > 0", name="mfg_bom_line_line_no_check"),
    CheckConstraint(rate_check("qty"), name="ck_mfg_bom_line_qty_positive"),
)
operation = Table(
    "mfg_bom_operation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("operation_key", String(100), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("rev_id", String(36), nullable=False),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    UniqueConstraint("company_id", "operation_key"),
)
TABLES = (revision, line, operation)
for _table in TABLES:
    _table.info["owner"] = "manufacturing"
    _table.info["runtime"] = APPEND
