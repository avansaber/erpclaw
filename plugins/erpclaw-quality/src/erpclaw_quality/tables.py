"""Inspection records and append-only templates. Goods and their quantities belong to their source apps."""
from sqlalchemy import (
    CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, Table, Text, UniqueConstraint, text,
)

from erpclaw_core.db import APPEND, Runtime, metadata

AWAITING = "awaiting verdict"
VERDICTED = "verdict recorded"
LINK_KINDS = ("purchase_receipt", "stock_receipt", "lot", "serial", "work_order")

template = Table(
    "quality_template", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("name", String(160), nullable=False),
    Column("name_key", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "item_id", "id"),
    Index("ix_quality_template_item", "company_id", "item_id", "created_at"),
)
template_line = Table(
    "quality_template_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("template_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("check_text", String(200), nullable=False),
    Column("specification", Text, nullable=False),
    ForeignKeyConstraint(["company_id", "template_id"], ["quality_template.company_id", "quality_template.id"]),
    UniqueConstraint("company_id", "template_id", "line_no"),
    CheckConstraint("line_no > 0", name="ck_quality_template_line_number"),
)
inspection = Table(
    "quality_inspection", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("recorded_date", Date, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("item", String(200), nullable=False),
    Column("warehouse_id", String(36)),
    Column("warehouse", String(140)),
    Column("link_kind", String(20), nullable=False),
    Column("target_id", String(36), nullable=False),
    Column("target_number", String(200), nullable=False),
    Column("source_line_id", String(36)),
    Column("source_line_no", Integer),
    # A lot or serial uses its own target ID as the pin. A work order can pin a tracking row on a completion.
    Column("pin_kind", String(6)),
    Column("pin_id", String(36)),
    Column("pin_number", String(200)),
    Column("template_id", String(36)),
    Column("state", String(20), nullable=False),
    Column("verdict", String(6)),
    Column("note", Text),
    Column("verdict_actor", String(200)),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "item_id", "template_id"],
                         ["quality_template.company_id", "quality_template.item_id", "quality_template.id"]),
    CheckConstraint(f"link_kind IN {LINK_KINDS}", name="ck_quality_inspection_link_kind"),
    CheckConstraint(
        "(link_kind IN ('purchase_receipt', 'stock_receipt', 'work_order')"
        " AND source_line_id IS NOT NULL AND source_line_no IS NOT NULL AND source_line_no > 0)"
        " OR (link_kind IN ('lot', 'serial') AND source_line_id IS NULL AND source_line_no IS NULL)",
        name="ck_quality_inspection_line_pin",
    ),
    CheckConstraint(
        "(link_kind IN ('purchase_receipt', 'stock_receipt') AND pin_kind IS NULL"
        " AND pin_id IS NULL AND pin_number IS NULL)"
        " OR (link_kind IN ('lot', 'serial', 'work_order') AND pin_kind IS NOT NULL"
        " AND pin_kind IN ('lot', 'serial') AND pin_id IS NOT NULL AND pin_number IS NOT NULL"
        " AND warehouse_id IS NOT NULL AND warehouse IS NOT NULL"
        " AND (link_kind = 'work_order' OR (pin_kind = link_kind AND pin_id = target_id"
        " AND pin_number = target_number)))",
        name="ck_quality_inspection_tracking_pin",
    ),
    CheckConstraint(
        f"(state = '{AWAITING}' AND verdict IS NULL AND note IS NULL AND verdict_actor IS NULL)"
        f" OR (state = '{VERDICTED}' AND verdict_actor IS NOT NULL AND verdict IS NOT NULL"
        " AND (verdict = 'accept' OR (verdict = 'reject' AND note IS NOT NULL AND note <> '')))",
        name="ck_quality_inspection_verdict",
    ),
    Index("ix_quality_inspection_newest", "company_id", "created_at"),
)
inspection_line = Table(
    "quality_inspection_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("inspection_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("check_text", String(200), nullable=False),
    Column("specification", Text, nullable=False),
    Column("result", String(4), nullable=False),
    ForeignKeyConstraint(["company_id", "inspection_id"], ["quality_inspection.company_id", "quality_inspection.id"]),
    UniqueConstraint("company_id", "inspection_id", "line_no"),
    CheckConstraint("line_no > 0", name="ck_quality_inspection_line_number"),
    CheckConstraint("result IN ('pass', 'fail')", name="ck_quality_inspection_line_result"),
)

TABLES = (template, template_line, inspection, inspection_line)
for table in TABLES:
    table.info.update(owner="quality", runtime=APPEND)
inspection.info["runtime"] = Runtime(insert=True, update=("state", "verdict", "note", "verdict_actor"))

NC_OPEN = "open"
NC_STATUSES = ("open", "resolved", "cancelled")
NC_LINK_KINDS = (*LINK_KINDS, "delivery")
ACTION_KINDS = ("corrective", "preventive")
OPEN_PIN = ("company_id", "link_kind", "target_id", "source_line_id", "lot_id", "serial_id")

non_conformance = Table(
    "quality_non_conformance", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("subject", String(200), nullable=False),
    Column("details", Text, nullable=False),
    Column("status", String(10), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("closed_by", String(200)),
    Column("closed_date", Date),
    Column("inspection_id", String(36)),
    Column("link_kind", String(20), nullable=False),
    Column("target_id", String(36), nullable=False),
    Column("target_number", String(200), nullable=False),
    Column("source_line_id", String(36)),
    Column("source_line_no", Integer),
    Column("item_id", String(36), nullable=False),
    Column("item", String(200), nullable=False),
    Column("warehouse_id", String(36)),
    Column("warehouse", String(140)),
    Column("lot_id", String(36)),
    Column("lot", String(200)),
    Column("serial_id", String(36)),
    Column("serial", String(200)),
    Column("raised_state", String(200)),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "inspection_id"], ["quality_inspection.company_id", "quality_inspection.id"]),
    CheckConstraint(f"link_kind IN {NC_LINK_KINDS}", name="ck_quality_nc_link_kind"),
    CheckConstraint(
        "(status = 'open' AND closed_by IS NULL AND closed_date IS NULL)"
        " OR (status IN ('resolved', 'cancelled') AND closed_by IS NOT NULL AND closed_date IS NOT NULL)",
        name="ck_quality_nc_closure",
    ),
    CheckConstraint(
        "(source_line_id IS NULL) = (source_line_no IS NULL) AND (source_line_no IS NULL OR source_line_no > 0)"
        " AND (lot_id IS NULL) = (lot IS NULL) AND (serial_id IS NULL) = (serial IS NULL)"
        " AND (link_kind = 'work_order' OR source_line_id IS NOT NULL OR lot_id IS NOT NULL OR serial_id IS NOT NULL)",
        name="ck_quality_nc_pin",
    ),
    Index("ix_quality_nc_newest", "company_id", "created_at"),
)
OPEN_PIN_WHERE = text("status = 'open'")
Index("uq_quality_nc_open_pin", *(non_conformance.c[key] for key in OPEN_PIN),
      unique=True, postgresql_nulls_not_distinct=True, postgresql_where=OPEN_PIN_WHERE)

action = Table(
    "quality_action", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("number", String(40), nullable=False),
    Column("non_conformance_id", String(36), nullable=False),
    Column("kind", String(10), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "non_conformance_id"],
                         ["quality_non_conformance.company_id", "quality_non_conformance.id"]),
    CheckConstraint(f"kind IN {ACTION_KINDS}", name="ck_quality_action_kind"),
    Index("ix_quality_action_parent", "company_id", "non_conformance_id", "created_at"),
)
resolution = Table(
    "quality_resolution", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("action_id", String(36), nullable=False),
    Column("position", Integer, nullable=False),
    Column("problem", Text, nullable=False),
    Column("who", String(200), nullable=False),
    Column("due_date", Date, nullable=False),
    Column("status", String(8), nullable=False),
    Column("resolution", Text),
    Column("completed_date", Date),
    ForeignKeyConstraint(["company_id", "action_id"], ["quality_action.company_id", "quality_action.id"]),
    UniqueConstraint("company_id", "action_id", "position"),
    CheckConstraint("position > 0", name="ck_quality_resolution_position"),
    CheckConstraint(
        "(status = 'open' AND resolution IS NULL AND completed_date IS NULL)"
        " OR (status = 'complete' AND resolution IS NOT NULL AND completed_date IS NOT NULL)",
        name="ck_quality_resolution_completion",
    ),
)

TABLES += (non_conformance, action, resolution)
non_conformance.info.update(owner="quality", runtime=Runtime(insert=True, update=("status", "closed_by", "closed_date")))
action.info.update(owner="quality", runtime=APPEND)
resolution.info.update(owner="quality", runtime=Runtime(insert=True, update=("status", "resolution", "completed_date")))
