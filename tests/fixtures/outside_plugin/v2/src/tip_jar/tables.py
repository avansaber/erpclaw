"""Tables owned by the tip jar plugin. Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; numbers are unique per company. A tip's amount is not kept
here: it is its posting's, read from the ledger, so marking a tip as thanked
changes no table that holds money. The runtime login adds tips and changes
only the thanked mark.
"""
from sqlalchemy import (Boolean, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, String, Table, Text,
                        UniqueConstraint)

from erpclaw_core.db import Runtime, metadata

tip = Table(
    "tip_jar_tip", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("received_on", Date, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("income_id", String(36), nullable=False),
    Column("thanked", Boolean, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("note", Text, nullable=True),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_tip_jar_tip_account"),
    ForeignKeyConstraint(["company_id", "income_id"], ["account.company_id", "account.id"],
                         name="fk_tip_jar_tip_income"),
    UniqueConstraint("company_id", "id", name="uq_tip_jar_tip_company_id"),
    UniqueConstraint("company_id", "number", name="uq_tip_jar_tip_number"),
    UniqueConstraint("operation_key", name="uq_tip_jar_tip_operation_key"),
    info={"owner": "tip_jar", "runtime": Runtime(insert=True, update=("thanked",))},
)
