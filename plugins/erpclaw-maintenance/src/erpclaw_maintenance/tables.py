"""Company-scoped equipment, service requests and preventive schedules."""
from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Index, Integer, String, Table, Text, UniqueConstraint, false)

from erpclaw_core.db import Runtime, metadata

ACTIVE_SERIAL_INDEX = "uq_maint_equipment_active_serial"

equipment = Table(
    "maint_equipment", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("name", String(200), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("item_id", String(36)),
    Column("serial", Text),
    Column("note", Text),
    Column("active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"]),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"]),
    CheckConstraint("serial IS NULL OR item_id IS NOT NULL"),
    info={"owner": "maintenance"},
)
Index(ACTIVE_SERIAL_INDEX, equipment.c.company_id, equipment.c.item_id, equipment.c.serial, unique=True,
      postgresql_where=equipment.c.active & equipment.c.serial.is_not(None))
equipment.info["runtime"] = Runtime(insert=True, update=("name", "customer_id", "item_id", "serial", "note", "active"))

request = Table(
    "maint_request", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("subject", String(200), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("equipment", String(40)),
    Column("due_date", Date),
    Column("note", Text),
    Column("status", String(10), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"]),
    ForeignKeyConstraint(["company_id", "equipment"], ["maint_equipment.company_id", "maint_equipment.number"]),
    CheckConstraint("status IN ('open', 'closed', 'cancelled')"),
    info={"owner": "maintenance"},
)
request.info["runtime"] = Runtime(insert=True, update=("status",))

schedule = Table(
    "maint_schedule", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("equipment", String(40), nullable=False),
    Column("title", String(200), nullable=False),
    Column("interval_days", BigInteger, nullable=False),
    Column("next_due", Date, nullable=False),
    Column("note", Text),
    Column("active", Boolean, nullable=False),
    Column("last_visit", String(40)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "equipment"], ["maint_equipment.company_id", "maint_equipment.number"]),
    CheckConstraint("interval_days >= 1"),
    info={"owner": "maintenance"},
)
schedule.info["runtime"] = Runtime(insert=True, update=("title", "interval_days", "next_due", "note", "active", "last_visit"))



visit = Table(
    "maint_visit", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("equipment", String(40), nullable=False),
    Column("request", String(40)),
    Column("schedule", String(40)),
    Column("customer_id", String(36), nullable=False),
    Column("visit_date", Date, nullable=False),
    Column("minutes", BigInteger, nullable=False),
    Column("work_done", Text, nullable=False),
    Column("status", String(10), nullable=False),
    Column("invoice_id", String(36)),
    Column("invoice_number", String(40)),
    # The issue card saves this link in the same transaction as the immutable ledger posting.
    Column("issue_posting_id", String(36)),
    Column("parts_issued", Boolean, nullable=False, server_default=false()),
    Column("prior_next_due", Date),
    Column("prior_last_visit", String(40)),
    UniqueConstraint("company_id", "number"),
    UniqueConstraint("company_id", "id"),
    ForeignKeyConstraint(["company_id", "equipment"], ["maint_equipment.company_id", "maint_equipment.number"]),
    ForeignKeyConstraint(["company_id", "request"], ["maint_request.company_id", "maint_request.number"]),
    ForeignKeyConstraint(["company_id", "schedule"], ["maint_schedule.company_id", "maint_schedule.number"]),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"]),
    CheckConstraint("minutes >= 0"),
    CheckConstraint("status IN ('recorded', 'issued', 'billed', 'cancelled')"),
    info={"owner": "maintenance",
          "runtime": Runtime(insert=True, update=("status", "invoice_id", "invoice_number", "issue_posting_id",
                                                 "parts_issued"))},
)

visit_part = Table(
    "maint_visit_part", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("visit_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("quantity", Text, nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("warehouse_name", String(140), nullable=False),
    Column("lot", String(140)),
    Column("serial", String(140)),
    UniqueConstraint("company_id", "visit_id", "line_no"),
    ForeignKeyConstraint(["company_id", "visit_id"], ["maint_visit.company_id", "maint_visit.id"]),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"]),
    info={"owner": "maintenance", "runtime": Runtime(insert=True)},
)

TABLES = (equipment, request, schedule, visit, visit_part)
