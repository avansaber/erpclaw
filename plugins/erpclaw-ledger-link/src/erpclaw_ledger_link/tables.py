"""Ledger batch storage for the books: one batch, its postings, and what came out of it."""
from __future__ import annotations

from sqlalchemy import (CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        String, Table, Text, UniqueConstraint)

from erpclaw_core.db import APPEND, Runtime, metadata

batch = Table(
    "ll_batch", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("status", String(12), nullable=False),
    Column("first_date", Date, nullable=False),
    Column("last_date", Date, nullable=False),
    Column("posting_count", Integer, nullable=False),
    Column("debit_total", Text, nullable=False),
    Column("credit_total", Text, nullable=False),
    Column("file_name", Text, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("export_count", Integer, nullable=False),
    Column("confirmed_on", Date),
    Column("confirmed_by", Text),
    Column("operation_key", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_ll_batch_company_id"),
    UniqueConstraint("company_id", "number", name="uq_ll_batch_number"),
    UniqueConstraint("company_id", "operation_key", name="uq_ll_batch_operation_key"),
    CheckConstraint("status IN ('generated', 'confirmed')", name="ck_ll_batch_status"),
    info={"runtime": Runtime(insert=True, update=("status", "confirmed_on", "confirmed_by",
                                                    "export_count", "file_name"))},
)

batch_posting = Table(
    "ll_batch_posting", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("batch_id", String(36), nullable=False),
    Column("posting_id", String(36), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_ll_batch_posting_company_id"),
    UniqueConstraint("company_id", "posting_id", name="uq_ll_batch_posting_once"),
    ForeignKeyConstraint(["company_id", "batch_id"], ["ll_batch.company_id", "ll_batch.id"],
                         name="fk_ll_batch_posting_batch"),
    ForeignKeyConstraint(["company_id", "posting_id"], ["posting.company_id", "posting.id"],
                         name="fk_ll_batch_posting_posting"),
    info={"runtime": APPEND},
)

TABLES = (batch, batch_posting)
for _table in TABLES:
    _table.info["owner"] = "ledger_link"
