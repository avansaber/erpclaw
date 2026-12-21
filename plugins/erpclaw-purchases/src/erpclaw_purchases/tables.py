"""Tables owned by the purchases plugin (prefix purchase_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`; lines carry their document's currency through that key;
amounts are `MoneyText` at the currency's scale; numbers are unique per
company. The branch's triggers keep a submitted document fixed: status only
moves forward, lines go only into a draft, and nothing is replaced or deleted
once submitted.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Index, Integer, String, Table, Text, UniqueConstraint, false, text)

from erpclaw_core.db import (APPEND, Money, MoneyText, Qty, Runtime, metadata, rate8_check, rate_check,
                           scale_check, sign_check)

from . import order_tables as ot
from . import reorder_tables as rt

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
    # A bill brought in from earlier books keeps its own date, its old number and its origin here, at the end
    # like the columns above; the bill date stays the books' date. `opening` marks such a document; `made_by`
    # names what made it. The due date is the document's own and may be before the bill date; no check forbids that.
    Column("original_date", Date, nullable=True),
    Column("old_number", Text, nullable=True),
    Column("opening", Boolean, nullable=False, server_default=false()),
    Column("made_by", Text, nullable=True),
    Column("hold_reason", Text, nullable=True),
    # The cancelled bill this bill corrects (purchases_0009): one correction for each, a draft's included.
    Column("corrects_bill_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_purchase_bill_supplier"),
    ForeignKeyConstraint(["company_id", "corrects_bill_id"], ["purchase_bill.company_id", "purchase_bill.id"],
                         name="fk_purchase_bill_corrects"),
    Index("uq_purchase_bill_corrects", "company_id", "corrects_bill_id", unique=True,
          postgresql_where=text("corrects_bill_id IS NOT NULL")),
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
    Column("dimension_set_id", String(36), nullable=True),  # the line's tags, in the core tag store (else none)
    Column("item_id", String(36), nullable=True),
    Column("order_line_id", String(36), nullable=True),
    Column("receipt_line_id", String(36), nullable=True),
    Column("quantity", Qty, nullable=True),
    Column("rate", Money, nullable=True),
    Column("cleared", MoneyText, nullable=True),
    ForeignKeyConstraint(["company_id", "bill_id", "currency"],
                         ["purchase_bill.company_id", "purchase_bill.id", "purchase_bill.currency"],
                         name="fk_purchase_bill_line_bill"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_purchase_bill_line_account"),
    ForeignKeyConstraint(["company_id", "dimension_set_id"], ["dimension_set.company_id", "dimension_set.id"],
                         name="fk_purchase_bill_line_dimension_set"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_purchase_bill_line_item"),
    ForeignKeyConstraint(["company_id", "order_line_id"],
                         ["purchase_order_line.company_id", "purchase_order_line.id"],
                         name="fk_purchase_bill_line_order_line"),
    ForeignKeyConstraint(["company_id", "receipt_line_id"],
                         ["purchase_receipt_line.company_id", "purchase_receipt_line.id"],
                         name="fk_purchase_bill_line_receipt_line"),
    UniqueConstraint("company_id", "id", name="uq_purchase_bill_line_company_id"),
    *_amount("purchase_bill_line", "amount", "positive"),
    CheckConstraint(rate_check("quantity"), name="ck_purchase_bill_line_quantity"),
    CheckConstraint(rate_check("rate"), name="ck_purchase_bill_line_rate"),
    CheckConstraint(scale_check("cleared", "currency"), name="ck_purchase_bill_line_cleared_scale"),
    CheckConstraint(sign_check("cleared", "positive"), name="ck_purchase_bill_line_cleared_sign"),
    CheckConstraint("((item_id IS NOT NULL AND quantity IS NOT NULL AND rate IS NOT NULL) OR "
                    "(item_id IS NULL AND quantity IS NULL AND rate IS NULL))",
                    name="ck_purchase_bill_line_item_group"),
    CheckConstraint("order_line_id IS NULL OR item_id IS NOT NULL",
                    name="ck_purchase_bill_line_order_needs_item"),
    CheckConstraint("receipt_line_id IS NULL OR order_line_id IS NOT NULL",
                    name="ck_purchase_bill_line_receipt_needs_order"),
    CheckConstraint("cleared IS NULL OR order_line_id IS NOT NULL",
                    name="ck_purchase_bill_line_cleared_needs_order"),
)

supplier_bank = Table(
    "supplier_bank", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("label", String(60), nullable=True),
    Column("account_name", String(200), nullable=True),
    Column("number", String(60), nullable=True),
    Column("iban", String(34), nullable=True),
    Column("bic", String(11), nullable=True),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_supplier_bank_supplier"),
    UniqueConstraint("company_id", "id", name="uq_supplier_bank_company_id"),
    UniqueConstraint("company_id", "supplier_id", "label", name="uq_supplier_bank_label"),
)

supplier_profile = Table(
    "supplier_profile", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("type", String(40), nullable=True),
    Column("note", Text, nullable=True),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_supplier_profile_supplier"),
    UniqueConstraint("company_id", "id", name="uq_supplier_profile_company_id"),
    UniqueConstraint("company_id", "supplier_id", name="uq_supplier_profile_supplier"),
)

TABLES = ((purchase_bill, purchase_bill_line, supplier_bank, supplier_profile) + ot.TABLES
          + rt.TABLES)

# Ownership is a mark on each table (plugin interface: not inferred from import order).
for _table in TABLES:
    _table.info["owner"] = "purchases"
    _table.info["runtime"] = APPEND  # the PostgreSQL runtime role's privileges
purchase_bill.info["runtime"] = Runtime(insert=True, update=("status", "submit_operation_key", "cancel_operation_key"))
supplier_bank.info["runtime"] = Runtime(insert=True, update=("account_name", "number", "iban", "bic"))
ot.purchase_order.info["runtime"] = Runtime(
    insert=True, update=("untaxed", "tax", "total", "delivery_date", "payment_days", "terms_note",
                         "delivery_note", "requester", "supplier_ref", "revision", "status", "sent_at",
                         "confirmed_at", "confirmation_no", "closed_at", "cancelled_at"))
ot.purchase_order_line.info["runtime"] = Runtime(
    insert=True, update=("quantity", "rate", "discount_percent", "amount", "expected_date", "description",
                         "account_id", "dimension_set_id", "taxes", "untaxed"), delete=True)
ot.purchase_receipt.info["runtime"] = Runtime(insert=True, update=("status", "cancel_operation_key"))
ot.purchase_match_settings.info["runtime"] = Runtime(
    insert=True, update=("quantity_percent", "price_percent", "bill_needs_order", "bill_needs_receipt",
                         "updated_at"))
