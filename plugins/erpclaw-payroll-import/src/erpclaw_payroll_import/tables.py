"""Payroll import storage: provider maps by version, and the runs booked through them."""
from __future__ import annotations

from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Index, Integer, String, Table, Text, UniqueConstraint, text)

from erpclaw_core.db import APPEND, Runtime, metadata

pay_map = Table(
    "pay_map", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("provider", Text, nullable=False),
    Column("version", Integer, nullable=False),
    Column("approved_on", Date, nullable=False),
    Column("approved_by", Text, nullable=False),
    Column("operation_key", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_pay_map_company_id"),
    UniqueConstraint("company_id", "provider", "version", name="uq_pay_map_provider_version"),
    UniqueConstraint("company_id", "operation_key", name="uq_pay_map_operation_key"),
    info={"runtime": APPEND},
)

pay_map_line = Table(
    "pay_map_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("map_id", String(36), nullable=False),
    Column("code", Text, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("is_net_pay", Boolean, nullable=False, server_default="false"),
    UniqueConstraint("company_id", "id", name="uq_pay_map_line_company_id"),
    UniqueConstraint("company_id", "map_id", "code", name="uq_pay_map_line_code"),
    ForeignKeyConstraint(["company_id", "map_id"], ["pay_map.company_id", "pay_map.id"],
                         name="fk_pay_map_line_map"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_pay_map_line_account"),
    info={"runtime": APPEND},
)

pay_run = Table(
    "pay_run", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("provider", Text, nullable=False),
    Column("run_id", Text, nullable=False),
    Column("number", Text, nullable=False),
    Column("pay_date", Date, nullable=False),
    Column("period_start", Date, nullable=False),
    Column("period_end", Date, nullable=False),
    Column("map_id", String(36), nullable=False),
    Column("map_version", Integer, nullable=False),
    Column("total", Text, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("posting_id", String(36), nullable=False),
    Column("reversal_posting_id", String(36)),
    Column("status", String(12), nullable=False),
    Column("operation_key", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_pay_run_company_id"),
    UniqueConstraint("company_id", "provider", "run_id", name="uq_pay_run_provider_run"),
    UniqueConstraint("company_id", "number", name="uq_pay_run_number"),
    UniqueConstraint("company_id", "operation_key", name="uq_pay_run_operation_key"),
    CheckConstraint("status IN ('posted', 'reversed')", name="ck_pay_run_status"),
    ForeignKeyConstraint(["company_id", "map_id"], ["pay_map.company_id", "pay_map.id"],
                         name="fk_pay_run_map"),
    ForeignKeyConstraint(["company_id", "posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_pay_run_posting"),
    ForeignKeyConstraint(["company_id", "reversal_posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_pay_run_reversal"),
    info={"runtime": Runtime(insert=True, update=("status", "reversal_posting_id"))},
)

pay_run_line = Table(
    "pay_run_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("run_pk", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("code", Text, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("debit", Text, nullable=False),
    Column("credit", Text, nullable=False),
    UniqueConstraint("company_id", "id", name="uq_pay_run_line_company_id"),
    ForeignKeyConstraint(["company_id", "run_pk"], ["pay_run.company_id", "pay_run.id"],
                         name="fk_pay_run_line_run"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_pay_run_line_account"),
    info={"runtime": APPEND},
)

# Which posted entry paid how much of one liability account of one run. A link moves no money; taken back, the row
# stays with its status.
pay_run_payment = Table(
    "pay_run_payment", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("run_pk", String(36), nullable=False),
    Column("posting_id", String(36), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("amount", Text, nullable=False),
    Column("status", String(12), nullable=False),
    Column("operation_key", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_pay_run_payment_company_id"),
    CheckConstraint("status IN ('linked', 'taken_back')", name="ck_pay_run_payment_status"),
    ForeignKeyConstraint(["company_id", "run_pk"], ["pay_run.company_id", "pay_run.id"],
                         name="fk_pay_run_payment_run"),
    ForeignKeyConstraint(["company_id", "posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_pay_run_payment_posting"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_pay_run_payment_account"),
    Index("uq_pay_run_payment_linked", "company_id", "run_pk", "posting_id", "account_id", unique=True,
          postgresql_where=text("status = 'linked'"), sqlite_where=text("status = 'linked'")),
    info={"runtime": Runtime(insert=True, update=("status",))},
)

TABLES = (pay_map, pay_map_line, pay_run, pay_run_line, pay_run_payment)

for _table in TABLES:
    _table.info["owner"] = "payroll_import"
