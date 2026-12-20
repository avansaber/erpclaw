"""The table owned by the approvals app: one row per approval rule.

A rule names a write by its contract name, the amount in the books' currency a card must reach for the rule to
hold, the person who approves it, and the person it applies to (empty for everyone). The from amount is a setting,
not money the books hold, so it is exact decimal text with a check, not a money column. Rules are added and removed,
never changed.
"""
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, String, Table, Text, UniqueConstraint

from erpclaw_core.db import Runtime, metadata

# exact decimal text at or above zero, with no sign, no exponent and no grouping
FROM_AMOUNT_CHECK = r"from_amount ~ '^(0|[1-9][0-9]*)(\.[0-9]+)?$'"

approval_rule = Table(
    "approval_rule", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("document", String(100), nullable=False),  # the contract name of the write the rule bands
    Column("from_amount", Text, nullable=False),
    Column("approver_id", String(36), ForeignKey("principal.id"), nullable=False),
    Column("applies_to_id", String(36), nullable=False),  # a principal's id, or empty for everyone
    Column("operation_key", String(36), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "document", "from_amount", "applies_to_id", name="uq_approval_rule_band"),
    UniqueConstraint("operation_key", name="uq_approval_rule_operation_key"),
    CheckConstraint(FROM_AMOUNT_CHECK, name="ck_approval_rule_from_amount"),
    info={"owner": "approvals", "runtime": Runtime(insert=True, delete=True)},
)

TABLES = [approval_rule]
