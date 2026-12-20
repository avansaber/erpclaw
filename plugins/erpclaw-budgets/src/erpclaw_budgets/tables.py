"""Saved budgets and their twelve monthly amounts."""
from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
                        String, Table, Text, UniqueConstraint, text)

from erpclaw_core.db import Runtime, metadata

budget = Table(
    "budget", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("fiscal_year_id", String(36), nullable=False),
    Column("tag_value_id", String(36)),
    Column("action", String(4), nullable=False),
    Column("archived", Boolean, nullable=False),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "number"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"]),
    ForeignKeyConstraint(["company_id", "fiscal_year_id"], ["fiscal_year.company_id", "fiscal_year.id"]),
    ForeignKeyConstraint(["company_id", "tag_value_id"], ["dimension_value.company_id", "dimension_value.id"]),
    CheckConstraint("action IN ('warn','stop')", name="ck_budget_action"),
    Index("uq_budget_scope", "company_id", "account_id", "fiscal_year_id", "tag_value_id", unique=True,
          postgresql_where=text("NOT archived"), postgresql_nulls_not_distinct=True),
    info={"owner": "budgets", "runtime": Runtime(insert=True, update=("action", "archived"))},
)

budget_month = Table(
    "budget_month", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("budget_id", String(36), nullable=False),
    Column("period_no", Integer, nullable=False),
    Column("amount", String(20), nullable=False),
    ForeignKeyConstraint(["company_id", "budget_id"], ["budget.company_id", "budget.id"]),
    UniqueConstraint("company_id", "budget_id", "period_no"),
    CheckConstraint("period_no BETWEEN 1 AND 12", name="ck_budget_month"),
    CheckConstraint(r"amount ~ '^(0|[1-9][0-9]{0,14})(\.[0-9]{1,4})?$'", name="ck_budget_amount"),
    info={"owner": "budgets", "runtime": Runtime(insert=True, update=("amount",))},
)
budget_warning = Table(
    "budget_warning", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("budget_id", String(36), nullable=False),
    Column("period_id", String(36), nullable=False),
    Column("document", Text, nullable=False),
    Column("operation_key", String(64), nullable=False),
    Column("amount_over", String(36), nullable=False),
    Column("actor", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "budget_id"], ["budget.company_id", "budget.id"]),
    ForeignKeyConstraint(["company_id", "period_id"], ["fiscal_period.company_id", "fiscal_period.id"]),
    UniqueConstraint("company_id", "operation_key", "budget_id", "period_id"),
    Index("ix_budget_warning_company_time", "company_id", "created_at"),
    info={"owner": "budgets", "runtime": Runtime(insert=True)},
)

TABLES = [budget, budget_month, budget_warning]
