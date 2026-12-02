"""Tables owned by the expenses plugin (prefix purchase_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; amounts are `MoneyText` at the currency's scale; numbers
are unique per company. An expense is paid from birth: no status column.
"""
from sqlalchemy import (CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, String, Table,
                        Text, UniqueConstraint)

from erpclaw_core.db import APPEND, MoneyText, metadata, scale_check, sign_check


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


expense = Table(
    "purchase_expense", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("spent_on", Date, nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("paid_from_id", String(36), nullable=False),
    Column("note", Text, nullable=True),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("dimension_set_id", String(36), nullable=True),  # the expense's tags, in the core tag store (else none)
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_purchase_expense_account"),
    ForeignKeyConstraint(["company_id", "paid_from_id"], ["account.company_id", "account.id"],
                         name="fk_purchase_expense_paid_from"),
    ForeignKeyConstraint(["company_id", "dimension_set_id"], ["dimension_set.company_id", "dimension_set.id"],
                         name="fk_purchase_expense_dimension_set"),
    UniqueConstraint("company_id", "id", name="uq_purchase_expense_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_purchase_expense_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_purchase_expense_number"),
    UniqueConstraint("operation_key", name="uq_purchase_expense_operation_key"),
    *_amount("purchase_expense", "amount", "positive"),
    info={"owner": "expenses", "runtime": APPEND},
)
