"""Tables owned by the sales quotes plugin (prefix sales_estimate). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; lines carry their document's currency through that key;
amounts are `MoneyText` at the currency's scale; numbers are unique per
company. A quote never posts: changing it rewrites its own rows (total,
validity, lines) under the card's read-set lock, so the number stays while the
content moves; only the status flips and the invoice link move forward, and
back once when the converted invoice is cancelled (ordered to open, the link cleared). Each conversion is recorded in `sales_estimate_conversion`.
"""
from sqlalchemy import (CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
                        String, Table, UniqueConstraint)

from erpclaw_core.db import APPEND, Money, MoneyText, Qty, Runtime, metadata, rate_check, scale_check, sign_check

ESTIMATE_STATUS = "status in ('open','ordered','lost')"


def _sign(column: str, sign: str) -> str:
    return sign_check(column, sign)


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


estimate = Table(
    "sales_estimate", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("valid_till", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("status", String(8), nullable=False),
    Column("converted_invoice_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_estimate_customer"),
    UniqueConstraint("company_id", "id", name="uq_sales_estimate_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_estimate_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_estimate_number"),
    UniqueConstraint("operation_key", name="uq_sales_estimate_operation_key"),
    CheckConstraint(ESTIMATE_STATUS, name="ck_sales_estimate_status"),
    *_amount("sales_estimate", "total", "positive"),
)

estimate_line = Table(
    "sales_estimate_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("estimate_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("quantity", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("amount", MoneyText, nullable=False),
    # whether the customer's price list gave the rate: "yes", "no", or empty on a line made before the mark (sq_0004)
    Column("listed", String(3), nullable=True),
    ForeignKeyConstraint(["company_id", "estimate_id", "currency"],
                         ["sales_estimate.company_id", "sales_estimate.id", "sales_estimate.currency"],
                         name="fk_sales_estimate_line_estimate"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_sales_estimate_line_item"),
    UniqueConstraint("company_id", "id", name="uq_sales_estimate_line_company_id"),
    UniqueConstraint("estimate_id", "line_no", name="uq_sales_estimate_line_no"),
    CheckConstraint(rate_check("quantity"), name="ck_sales_estimate_line_quantity"),
    CheckConstraint(rate_check("rate"), name="ck_sales_estimate_line_rate"),
    CheckConstraint("listed IS NULL OR listed IN ('yes', 'no')", name="ck_sales_estimate_line_listed"),
    *_amount("sales_estimate_line", "amount", "positive"),
)

# The record of each conversion (sq_0002): the quote and the invoice as the converter linked it (an id or a
# number; the sales plugin owns the invoice table, so no key to it), with the time (null for the quotes already
# ordered when the record began). One row per conversion, never changed or deleted: it outlives the link that a
# cancel of the invoice clears, and a second conversion of the same quote adds a second row.
conversion = Table(
    "sales_estimate_conversion", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("estimate_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("converted_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(["company_id", "estimate_id"], ["sales_estimate.company_id", "sales_estimate.id"],
                         name="fk_sales_estimate_conversion_estimate"),
    UniqueConstraint("company_id", "estimate_id", "invoice_id", name="uq_sales_estimate_conversion"),
    Index("ix_sales_estimate_conversion_invoice", "company_id", "invoice_id"),
)

# Ownership is a mark on each table (plugin interface: not inferred from import order).
# A change rewrites the quote's own rows (the number stays, the total moves), so the
# policy grants exactly those columns: the content (total, valid_till), the read-back key (operation_key, last
# writer wins) and the forward flips (status, converted_invoice_id). Lines are replaced, never edited.
estimate.info["owner"] = "sales_quotes"
estimate.info["runtime"] = Runtime(insert=True, update=("status", "converted_invoice_id", "total", "valid_till",
                                                        "operation_key"))
estimate_line.info["owner"] = "sales_quotes"
estimate_line.info["runtime"] = Runtime(insert=True, delete=True)
conversion.info["owner"] = "sales_quotes"
conversion.info["runtime"] = APPEND  # append-only (sq_0002's triggers)
