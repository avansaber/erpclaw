"""Project, task and time entry storage for the books."""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Index, String, Table, Text, UniqueConstraint)

from erpclaw_core.db import APPEND, Runtime, metadata

project = Table(
    "proj_project", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("name", String(40), nullable=False),
    Column("name_key", Text, nullable=False),
    Column("tag_value_id", String(36), nullable=False),
    Column("customer_id", String(36)),
    Column("income_account_id", String(36)),
    Column("bill_rate", String(40), nullable=False),
    Column("cost_rate", String(40), nullable=False),
    Column("status", String(12), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("closed_on", Date),
    Column("closed_by", Text),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "number"),
    UniqueConstraint("company_id", "name_key"),
    UniqueConstraint("company_id", "tag_value_id"),
    ForeignKeyConstraint(["company_id", "tag_value_id"], ["dimension_value.company_id", "dimension_value.id"]),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"]),
    ForeignKeyConstraint(["company_id", "income_account_id"], ["account.company_id", "account.id"]),
    CheckConstraint("status IN ('open', 'closed')", name="ck_proj_project_status"),
    info={"runtime": Runtime(insert=True, update=("customer_id", "income_account_id", "bill_rate", "cost_rate",
                                                  "status", "closed_on", "closed_by"))},
)

task = Table(
    "proj_task", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("project_id", String(36), nullable=False),
    Column("name", String(100), nullable=False),
    Column("name_key", Text, nullable=False),
    UniqueConstraint("company_id", "project_id", "id"),
    UniqueConstraint("company_id", "project_id", "name_key"),
    ForeignKeyConstraint(["company_id", "project_id"], ["proj_project.company_id", "proj_project.id"]),
    info={"runtime": APPEND},
)

billing = Table(
    "proj_billing", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("project_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("invoice_number", String(40), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("total", String(40), nullable=False),
    Column("hours", Text, nullable=False),
    Column("operation_key", String(64), nullable=False),
    UniqueConstraint("company_id", "number"),
    UniqueConstraint("company_id", "invoice_id"),
    UniqueConstraint("company_id", "operation_key"),
    UniqueConstraint("company_id", "project_id", "id"),
    ForeignKeyConstraint(["company_id", "project_id"], ["proj_project.company_id", "proj_project.id"]),
    info={"runtime": APPEND},
)

time_entry = Table(
    "proj_time", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("project_id", String(36), nullable=False),
    Column("task_id", String(36)),
    Column("date", Date, nullable=False),
    Column("hours", String(500), nullable=False),
    Column("bill_rate", String(40), nullable=False),
    Column("cost_rate", String(40), nullable=False),
    Column("billable", Boolean, nullable=False),
    Column("note", String(500)),
    Column("state", String(12), nullable=False),
    Column("cancelled_on", Date),
    Column("cancelled_by", Text),
    Column("billing_id", String(36)),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "project_id"], ["proj_project.company_id", "proj_project.id"]),
    ForeignKeyConstraint(["company_id", "project_id", "task_id"],
                         ["proj_task.company_id", "proj_task.project_id", "proj_task.id"]),
    ForeignKeyConstraint(["company_id", "project_id", "billing_id"],
                         ["proj_billing.company_id", "proj_billing.project_id", "proj_billing.id"],
                         name="fk_proj_time_billing"),
    CheckConstraint(r"hours ~ '^(0|[1-9][0-9]*)(\.[0-9]+)?$' AND hours::numeric > 0 AND hours::numeric <= 24",
                    name="ck_proj_time_hours"),
    CheckConstraint("state IN ('recorded', 'cancelled')", name="ck_proj_time_state"),
    Index("ix_proj_time_project_date", "company_id", "project_id", "date"),
    info={"runtime": Runtime(insert=True, update=("state", "cancelled_on", "cancelled_by", "billing_id"))},
)

TABLES = [project, task, time_entry, billing]
for _table in TABLES:
    _table.info["owner"] = "projects"
