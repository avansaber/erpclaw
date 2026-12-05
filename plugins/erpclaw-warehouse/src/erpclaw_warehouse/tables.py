"""Tables owned by the warehouse plugin (prefix warehouse_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the core books rules: every reference to a
company-owned row is a composite key with `company_id`; numbers are unique per company. A pick list and a package
move no money, so quantities are plain text with canonical checks, never money columns. The warehouse keeps no key
to a stock or sales table: it holds their ids as text and reads them through their services.
"""
from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String,
                        Table, UniqueConstraint)

from erpclaw_core.db import APPEND, Runtime, metadata, rate_check


def canonical_check(column: str) -> str:
    """CHECK for a quantity left to pack: canonical decimal text (no trailing zeros), zero or positive, at most
    four places."""
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{0,3}}[1-9])?$'"


def _qty(table: str, column: str) -> list:  # a quantity to move: positive, canonical, at most four places
    return [CheckConstraint(rate_check(column), name=f"ck_{table}_{column}_positive"),
            CheckConstraint(canonical_check(column), name=f"ck_{table}_{column}_canonical")]


pick = Table(
    "warehouse_pick", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("order_number", String(40), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("status", String(10), nullable=False),
    Column("picker", String(60), nullable=True),
    Column("delivery_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_warehouse_pick_company_id"),
    UniqueConstraint("company_id", "number", name="uq_warehouse_pick_number"),
    UniqueConstraint("operation_key", name="uq_warehouse_pick_operation_key"),
    CheckConstraint("status in ('open','picked','done','cancelled')", name="ck_warehouse_pick_status"),
)

pick_line = Table(
    "warehouse_pick_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("pick_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("order_line_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("bin_id", String(36), nullable=True),
    Column("lot_id", String(36), nullable=True),
    Column("serial", String(60), nullable=True),
    Column("to_pick", String(40), nullable=False),
    Column("picked", String(40), nullable=False, server_default="0"),
    ForeignKeyConstraint(["company_id", "pick_id"], ["warehouse_pick.company_id", "warehouse_pick.id"],
                         name="fk_warehouse_pick_line_pick"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_warehouse_pick_line_item"),
    UniqueConstraint("company_id", "id", name="uq_warehouse_pick_line_company_id"),
    UniqueConstraint("pick_id", "line_no", name="uq_warehouse_pick_line_number"),
    CheckConstraint("line_no > 0", name="ck_warehouse_pick_line_number"),
    *_qty("warehouse_pick_line", "to_pick"),
    CheckConstraint(canonical_check("picked"), name="ck_warehouse_pick_line_picked"),
)

package = Table(
    "warehouse_package", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("number", String(40), nullable=False),
    Column("pick_id", String(36), nullable=False),
    Column("kind", String(8), nullable=False, server_default="box"),
    Column("barcode", String(64), nullable=True),
    Column("status", String(8), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "pick_id"], ["warehouse_pick.company_id", "warehouse_pick.id"],
                         name="fk_warehouse_package_pick"),
    UniqueConstraint("company_id", "id", name="uq_warehouse_package_company_id"),
    UniqueConstraint("company_id", "number", name="uq_warehouse_package_number"),
    UniqueConstraint("company_id", "barcode", name="uq_warehouse_package_barcode"),
    CheckConstraint("kind in ('box','pallet','envelope')", name="ck_warehouse_package_kind"),
    CheckConstraint("status in ('open','closed')", name="ck_warehouse_package_status"),
)

package_line = Table(
    "warehouse_package_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("package_id", String(36), nullable=False),
    Column("pick_line_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("lot_id", String(36), nullable=True),
    Column("qty", String(40), nullable=False),
    ForeignKeyConstraint(["company_id", "package_id"], ["warehouse_package.company_id", "warehouse_package.id"],
                         name="fk_warehouse_package_line_package"),
    ForeignKeyConstraint(["company_id", "pick_line_id"],
                         ["warehouse_pick_line.company_id", "warehouse_pick_line.id"],
                         name="fk_warehouse_package_line_pick_line"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_warehouse_package_line_item"),
    UniqueConstraint("company_id", "id", name="uq_warehouse_package_line_company_id"),
    *_qty("warehouse_package_line", "qty"),
)

TABLES = (pick, pick_line, package, package_line)
for _table in TABLES:
    _table.info["owner"] = "warehouse"
    # The runtime role appends; it changes no package or packed line.
    _table.info["runtime"] = APPEND  # the PostgreSQL runtime role's privileges
# A pick list's status changes when it is confirmed, cancelled or delivered, and the delivery that carried it is
# recorded then; nothing else of it changes. Listed in a card's read set, so approval locks the pick row (the runtime
# UPDATE mark).
pick.info["runtime"] = Runtime(insert=True, update=("status", "delivery_id"))
# Confirming a pick records each line's picked quantity, and nothing else of the line.
pick_line.info["runtime"] = Runtime(insert=True, update=("picked",))
