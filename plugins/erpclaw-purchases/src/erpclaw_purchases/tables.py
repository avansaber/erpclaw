"""Tables owned by the purchases plugin (prefix purchase_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; lines carry their document's currency through that key;
amounts are `MoneyText` at the currency's scale; numbers are unique per
company. The branch's triggers keep a submitted document fixed: status only
moves forward, lines go only into a draft, and nothing is replaced or deleted
once submitted.
"""
from sqlalchemy import (CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String,
                        Table, Text, UniqueConstraint)

from erpclaw_core.db import APPEND, Money, MoneyText, Runtime, metadata, rate8_check, scale_check, sign_check

BILL_STATUS = "status in ('draft','submitted','cancelled')"


def _sign(column: str, sign: str) -> str:
    return sign_check(column, sign)


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


purchase_bill = Table(
    "purchase_bill", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("bill_date", Date, nullable=False),
    Column("due_date", Date, nullable=False),
    Column("reference", Text, nullable=True),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("status", String(14), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("submit_operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # purchases_0002 then purchases_0003 add these at the end, in this order; bills.py's guards find them here.
    Column("rate", Money, nullable=True),
    Column("functional_currency", String(3), ForeignKey("currency.code", name="fk_purchase_bill_functional"),
           nullable=False),
    Column("functional_total", MoneyText, nullable=False),
    Column("cancel_operation_key", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_purchase_bill_supplier"),
    UniqueConstraint("company_id", "id", name="uq_purchase_bill_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_purchase_bill_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_purchase_bill_number"),
    UniqueConstraint("operation_key", name="uq_purchase_bill_operation_key"),
    UniqueConstraint("submit_operation_key", name="uq_purchase_bill_submit_key"),
    UniqueConstraint("cancel_operation_key", name="uq_purchase_bill_cancel_key"),
    CheckConstraint(BILL_STATUS, name="ck_purchase_bill_status"),
    *_amount("purchase_bill", "total", "positive"),
    CheckConstraint(rate8_check("rate"), name="ck_purchase_bill_rate"),
    CheckConstraint("(currency = functional_currency AND rate IS NULL) OR "
                    "(currency <> functional_currency AND rate IS NOT NULL)",
                    name="ck_purchase_bill_rate_home"),
    CheckConstraint(scale_check("functional_total", "functional_currency"),
                    name="ck_purchase_bill_functional_total_scale"),
    CheckConstraint(sign_check("functional_total", "positive"),
                    name="ck_purchase_bill_functional_total_sign"),
)

purchase_bill_line = Table(
    "purchase_bill_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("bill_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("note", Text, nullable=True),
    Column("line_no", Integer, nullable=True),
    ForeignKeyConstraint(["company_id", "bill_id", "currency"],
                         ["purchase_bill.company_id", "purchase_bill.id", "purchase_bill.currency"],
                         name="fk_purchase_bill_line_bill"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_purchase_bill_line_account"),
    UniqueConstraint("company_id", "id", name="uq_purchase_bill_line_company_id"),
    *_amount("purchase_bill_line", "amount", "positive"),
)

TABLES = (purchase_bill, purchase_bill_line)

# Ownership is a mark on each table (plugin interface: not inferred from import order).
for _table in TABLES:
    _table.info["owner"] = "purchases"
    _table.info["runtime"] = APPEND  # the PostgreSQL runtime role's privileges
purchase_bill.info["runtime"] = Runtime(insert=True, update=("status", "submit_operation_key", "cancel_operation_key"))
