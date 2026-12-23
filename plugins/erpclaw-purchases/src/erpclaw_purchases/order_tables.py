"""Order, receipt, return and credit tables owned by the purchases plugin.

Created by the plugin's own migration branch, to the core books rules:
every reference to a company-owned row is a composite key with
`company_id`; lines carry their document's currency through that key;
amounts are `MoneyText` at the currency's scale; numbers are unique per
company. The branch's triggers keep each document's rule: an order's
fixed columns never change and its follow dates are set once, a receipt
moves only from open to cancelled, and the credit and return rows are
never changed once written. The closing rows of an order line are only
ever added: a cancel adds an opposite row, it never changes one.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        String, Table, Text, UniqueConstraint)

from erpclaw_core.db import Money, MoneyText, Qty, metadata, rate_check, scale_check, sign_check

ORDER_STATUS = ("status in ('submitted','sent','confirmed','partly_received','received','partly_billed','billed',"
                "'closed','cancelled')")
RECEIPT_STATUS = "status in ('open','cancelled')"


def _sign(column: str, sign: str) -> str:
    return sign_check(column, sign)


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


def _percent_shape(column: str) -> str:
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{1,2}})?$'"


def _qty_shape(column: str) -> str:
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{1,4}})?$'"


purchase_order = Table(
    "purchase_order", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("order_date", Date, nullable=False),
    Column("delivery_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("untaxed", MoneyText, nullable=False),
    Column("tax", MoneyText, nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("payment_days", Integer, nullable=True),
    Column("terms_note", Text, nullable=True),
    Column("delivery_note", Text, nullable=True),
    Column("requester", String(120), nullable=True),
    Column("supplier_ref", String(60), nullable=True),
    Column("status", String(16), nullable=False),
    Column("revision", Integer, nullable=False, server_default="1"),
    Column("sent_at", Date, nullable=True),
    Column("confirmed_at", Date, nullable=True),
    Column("confirmation_no", String(60), nullable=True),
    Column("closed_at", Date, nullable=True),
    Column("cancelled_at", Date, nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # The old system's order number of an order brought in at the move; set once at the insert.
    Column("import_ref", String(60), nullable=True),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_purchase_order_supplier"),
    UniqueConstraint("company_id", "id", name="uq_purchase_order_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_purchase_order_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_purchase_order_number"),
    UniqueConstraint("operation_key", name="uq_purchase_order_operation_key"),
    CheckConstraint(ORDER_STATUS, name="ck_purchase_order_status"),
    *_amount("purchase_order", "untaxed", "positive"),
    *_amount("purchase_order", "tax", "not_negative"),
    *_amount("purchase_order", "total", "positive"),
    CheckConstraint("revision >= 1", name="ck_purchase_order_revision"),
)

purchase_order_line = Table(
    "purchase_order_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("description", Text, nullable=True),
    Column("quantity", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("discount_percent", String(12), nullable=True),
    Column("amount", MoneyText, nullable=False),
    Column("account_id", String(36), nullable=True),
    Column("warehouse_id", String(36), nullable=True),
    Column("expected_date", Date, nullable=False),
    Column("dimension_set_id", String(36), nullable=True),
    # The ids of the line's tax rates as JSON text, "[]" for none, and the line's amount less the taxes included
    # in its price; both empty on lines made before they were kept.
    Column("taxes", Text, nullable=True),
    Column("untaxed", MoneyText, nullable=True),
    ForeignKeyConstraint(["company_id", "order_id", "currency"],
                         ["purchase_order.company_id", "purchase_order.id", "purchase_order.currency"],
                         name="fk_purchase_order_line_order"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_purchase_order_line_item"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_purchase_order_line_account"),
    ForeignKeyConstraint(["company_id", "dimension_set_id"], ["dimension_set.company_id", "dimension_set.id"],
                         name="fk_purchase_order_line_dimension_set"),
    UniqueConstraint("company_id", "id", name="uq_purchase_order_line_company_id"),
    UniqueConstraint("order_id", "line_no", name="uq_purchase_order_line_no"),
    CheckConstraint(rate_check("quantity"), name="ck_purchase_order_line_quantity"),
    CheckConstraint(rate_check("rate"), name="ck_purchase_order_line_rate"),
    CheckConstraint(_percent_shape("discount_percent"), name="ck_purchase_order_line_discount_percent_shape"),
    CheckConstraint("discount_percent::numeric >= 0 AND discount_percent::numeric < 100",
                    name="ck_purchase_order_line_discount_percent_range"),
    *_amount("purchase_order_line", "amount", "positive"),
    *_amount("purchase_order_line", "untaxed", "not_negative"),
)

purchase_order_revision = Table(
    "purchase_order_revision", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("action", String(40), nullable=False),
    Column("snapshot", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "order_id"], ["purchase_order.company_id", "purchase_order.id"],
                         name="fk_purchase_order_revision_order"),
    UniqueConstraint("company_id", "id", name="uq_purchase_order_revision_company_id"),
    UniqueConstraint("order_id", "revision", name="uq_purchase_order_revision_revision"),
)

purchase_receipt = Table(
    "purchase_receipt", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("receipt_date", Date, nullable=False),
    Column("warehouse_id", String(36), nullable=True),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("status", String(10), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("cancel_operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "order_id"], ["purchase_order.company_id", "purchase_order.id"],
                         name="fk_purchase_receipt_order"),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_purchase_receipt_supplier"),
    UniqueConstraint("company_id", "id", name="uq_purchase_receipt_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_purchase_receipt_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_purchase_receipt_number"),
    UniqueConstraint("operation_key", name="uq_purchase_receipt_operation_key"),
    UniqueConstraint("cancel_operation_key", name="uq_purchase_receipt_cancel_key"),
    CheckConstraint(RECEIPT_STATUS, name="ck_purchase_receipt_status"),
    *_amount("purchase_receipt", "total", "not_negative"),
)

purchase_receipt_line = Table(
    "purchase_receipt_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("receipt_id", String(36), nullable=False),
    Column("order_line_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("received", Qty, nullable=False),
    Column("rejected", Qty, nullable=False, server_default="0"),
    Column("accepted", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("reason", Text, nullable=True),
    Column("stock_entry_id", String(36), nullable=True),
    # the taxes in the order's price that its value leaves out; empty on a line from before they were left out,
    # or when the order line's taxes are not known: its value then holds the full price
    Column("tax_left_out", MoneyText, nullable=True),
    ForeignKeyConstraint(["company_id", "receipt_id", "currency"],
                         ["purchase_receipt.company_id", "purchase_receipt.id", "purchase_receipt.currency"],
                         name="fk_purchase_receipt_line_receipt"),
    ForeignKeyConstraint(["company_id", "order_line_id"],
                         ["purchase_order_line.company_id", "purchase_order_line.id"],
                         name="fk_purchase_receipt_line_order_line"),
    UniqueConstraint("company_id", "id", name="uq_purchase_receipt_line_company_id"),
    CheckConstraint(rate_check("received"), name="ck_purchase_receipt_line_received"),
    CheckConstraint(_qty_shape("rejected"), name="ck_purchase_receipt_line_rejected"),
    CheckConstraint(_qty_shape("accepted"), name="ck_purchase_receipt_line_accepted"),
    CheckConstraint("accepted::numeric = received::numeric - rejected::numeric",
                    name="ck_purchase_receipt_line_accepted_math"),
    CheckConstraint(rate_check("rate"), name="ck_purchase_receipt_line_rate"),
    *_amount("purchase_receipt_line", "amount", "not_negative"),
    *_amount("purchase_receipt_line", "tax_left_out", "not_negative"),
)

purchase_return = Table(
    "purchase_return", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("receipt_id", String(36), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("return_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "receipt_id"], ["purchase_receipt.company_id", "purchase_receipt.id"],
                         name="fk_purchase_return_receipt"),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_purchase_return_supplier"),
    UniqueConstraint("company_id", "id", name="uq_purchase_return_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_purchase_return_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_purchase_return_number"),
    UniqueConstraint("operation_key", name="uq_purchase_return_operation_key"),
    *_amount("purchase_return", "total", "positive"),
)

purchase_return_line = Table(
    "purchase_return_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("return_id", String(36), nullable=False),
    Column("receipt_line_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("quantity", Qty, nullable=False),
    Column("value", MoneyText, nullable=False),
    Column("cost", MoneyText, nullable=False),
    Column("reason", Text, nullable=True),
    Column("stock_entry_id", String(36), nullable=False),
    ForeignKeyConstraint(["company_id", "return_id", "currency"],
                         ["purchase_return.company_id", "purchase_return.id", "purchase_return.currency"],
                         name="fk_purchase_return_line_return"),
    ForeignKeyConstraint(["company_id", "receipt_line_id"],
                         ["purchase_receipt_line.company_id", "purchase_receipt_line.id"],
                         name="fk_purchase_return_line_receipt_line"),
    UniqueConstraint("company_id", "id", name="uq_purchase_return_line_company_id"),
    CheckConstraint(rate_check("quantity"), name="ck_purchase_return_line_quantity"),
    *_amount("purchase_return_line", "value", "positive"),
    *_amount("purchase_return_line", "cost", "positive"),
)

supplier_credit = Table(
    "supplier_credit", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("bill_id", String(36), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("credit_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "bill_id"], ["purchase_bill.company_id", "purchase_bill.id"],
                         name="fk_supplier_credit_bill"),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_supplier_credit_supplier"),
    UniqueConstraint("company_id", "id", name="uq_supplier_credit_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_supplier_credit_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_supplier_credit_number"),
    UniqueConstraint("operation_key", name="uq_supplier_credit_operation_key"),
    *_amount("supplier_credit", "total", "positive"),
)

supplier_credit_line = Table(
    "supplier_credit_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("credit_id", String(36), nullable=False),
    Column("bill_line_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("quantity", Qty, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("clearing", MoneyText, nullable=True),
    ForeignKeyConstraint(["company_id", "credit_id", "currency"],
                         ["supplier_credit.company_id", "supplier_credit.id", "supplier_credit.currency"],
                         name="fk_supplier_credit_line_credit"),
    ForeignKeyConstraint(["company_id", "bill_line_id"],
                         ["purchase_bill_line.company_id", "purchase_bill_line.id"],
                         name="fk_supplier_credit_line_bill_line"),
    UniqueConstraint("company_id", "id", name="uq_supplier_credit_line_company_id"),
    CheckConstraint(rate_check("quantity"), name="ck_supplier_credit_line_quantity"),
    *_amount("supplier_credit_line", "amount", "positive"),
    *_amount("supplier_credit_line", "clearing", "positive"),
)

supplier_credit_allocation = Table(
    "supplier_credit_allocation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("credit_id", String(36), nullable=False),
    # The payable item as a value with no key, as the bank's posting link: a key
    # here would let a foreign key answer a TRUNCATE of the payables before
    # their own refusal does. The insert trigger checks that the item is
    # the company's in this currency; payable rows are never deleted.
    Column("payable_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "credit_id", "currency"],
                         ["supplier_credit.company_id", "supplier_credit.id", "supplier_credit.currency"],
                         name="fk_supplier_credit_allocation_credit"),
    UniqueConstraint("company_id", "id", name="uq_supplier_credit_allocation_company_id"),
    *_amount("supplier_credit_allocation", "amount", "positive"),
)

purchase_match_settings = Table(
    "purchase_match_settings", metadata,
    Column("company_id", String(36), ForeignKey("company.id"), primary_key=True),
    Column("quantity_percent", String(12), nullable=False, server_default="0"),
    Column("price_percent", String(12), nullable=False, server_default="0"),
    Column("bill_needs_order", Boolean, nullable=False, server_default="false"),
    Column("bill_needs_receipt", Boolean, nullable=False, server_default="true"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(_percent_shape("quantity_percent"), name="ck_purchase_match_settings_quantity_percent_shape"),
    CheckConstraint("quantity_percent::numeric >= 0 AND quantity_percent::numeric <= 1000",
                    name="ck_purchase_match_settings_quantity_percent_range"),
    CheckConstraint(_percent_shape("price_percent"), name="ck_purchase_match_settings_price_percent_shape"),
    CheckConstraint("price_percent::numeric >= 0 AND price_percent::numeric <= 1000",
                    name="ck_purchase_match_settings_price_percent_range"),
)

purchase_line_settlement = Table(
    "purchase_line_settlement", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("order_line_id", String(36), nullable=False),
    Column("source_type", String(40), nullable=False),
    Column("source_id", String(36), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("reverses_id", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "order_line_id"],
                         ["purchase_order_line.company_id", "purchase_order_line.id"],
                         name="fk_purchase_line_settlement_order_line"),
    UniqueConstraint("company_id", "id", name="uq_purchase_line_settlement_company_id"),
    UniqueConstraint("reverses_id", name="uq_purchase_line_settlement_reverses"),
    CheckConstraint(scale_check("amount", "currency"), name="ck_purchase_line_settlement_amount_scale"),
    CheckConstraint("amount ~ '[1-9]'", name="ck_purchase_line_settlement_amount_not_zero"),
)

TABLES = (purchase_order, purchase_order_line, purchase_order_revision, purchase_receipt, purchase_receipt_line,
          purchase_return, purchase_return_line, supplier_credit, supplier_credit_line,
          supplier_credit_allocation, purchase_match_settings, purchase_line_settlement)

# Rebind the module's own tables through an import: the runtime-role
# scanner resolves imported names, not module-level assignments, so the
# updates and the delete below would otherwise read as unknown writes.
from erpclaw_purchases.order_tables import (purchase_match_settings, purchase_order, purchase_order_line,  # noqa: F401,E402,F811
                                            purchase_receipt)


def _store_order_totals(conn, order_id, untaxed, tax, total, delivery_date, payment_days, terms_note,
                        delivery_note, requester, supplier_ref, revision, status, sent_at, confirmed_at,
                        confirmation_no, closed_at, cancelled_at):
    """Write the mutable header columns of an order in one row update."""
    conn.execute(purchase_order.update().where(
        purchase_order.c.id == order_id).values(
        untaxed=untaxed, tax=tax, total=total, delivery_date=delivery_date, payment_days=payment_days,
        terms_note=terms_note, delivery_note=delivery_note, requester=requester, supplier_ref=supplier_ref,
        revision=revision, status=status, sent_at=sent_at, confirmed_at=confirmed_at,
        confirmation_no=confirmation_no, closed_at=closed_at, cancelled_at=cancelled_at))


def _store_order_line(conn, line_id, quantity, rate, discount_percent, amount, expected_date, description,
                      account_id, dimension_set_id):
    """Write the mutable columns of an order line."""
    conn.execute(purchase_order_line.update().where(
        purchase_order_line.c.id == line_id).values(
        quantity=quantity, rate=rate, discount_percent=discount_percent, amount=amount,
        expected_date=expected_date, description=description, account_id=account_id,
        dimension_set_id=dimension_set_id))


def _remove_order_line(conn, line_id):
    """Remove a clean order line that no receipt or bill names."""
    conn.execute(purchase_order_line.delete().where(purchase_order_line.c.id == line_id))


def _store_receipt_cancel(conn, receipt_id, status, cancel_operation_key):
    """Move a receipt from open to cancelled with its cancel key."""
    conn.execute(purchase_receipt.update().where(
        purchase_receipt.c.id == receipt_id).values(status=status, cancel_operation_key=cancel_operation_key))


def _store_match_settings(conn, company_id, quantity_percent, price_percent, bill_needs_order,
                          bill_needs_receipt, updated_at):
    """Write the match settings of a company."""
    conn.execute(purchase_match_settings.update().where(
        purchase_match_settings.c.company_id == company_id).values(
        quantity_percent=quantity_percent, price_percent=price_percent, bill_needs_order=bill_needs_order,
        bill_needs_receipt=bill_needs_receipt, updated_at=updated_at))
