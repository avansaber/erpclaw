"""Tables owned by the sales plugin (prefix sales_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a
company-owned row is a composite key with `company_id`; lines and
allocations carry their document's currency through that key; amounts are
`MoneyText` at the currency's scale; numbers are unique per company. The
branch's triggers keep a submitted document fixed: status only moves
forward, lines go only into a draft, and nothing is replaced or deleted
once submitted.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, String, Table, Text, UniqueConstraint, false)

from erpclaw_core.db import (APPEND, Money, MoneyText, Qty, Runtime, metadata, rate8_check, rate_check, scale_check,
                           sign_check)

INVOICE_STATUS = "status in ('draft','submitted','partly_paid','paid','credited','written_off','cancelled')"
ORDER_STATUS = "status in ('submitted','partly_delivered','delivered','completed','cancelled')"
PAYMENT_STATUS = "status in ('submitted','cancelled')"
def _sign(column: str, sign: str) -> str:
    return sign_check(column, sign)


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


def _functional(table: str, column: str, sign: str) -> list:
    """A books figure: at the functional currency's scale, with its sign (an invoice's functional total and
    outstanding; the allocation's functional amount has no functional currency of its own, so it keeps a sign
    check only, as the core payable allocation does)."""
    return [CheckConstraint(scale_check(column, "functional_currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


def _qty0_check(column: str) -> str:
    """CHECK for a quantity that may be zero: canonical decimal text, zero or positive, at most four places."""
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{0,3}}[1-9])?$'"


def _rate_home(table: str) -> CheckConstraint:
    """A home document keeps no rate; a foreign one always has one."""
    return CheckConstraint("(currency = functional_currency AND rate IS NULL) OR "
                           "(currency <> functional_currency AND rate IS NOT NULL)",
                           name=f"ck_{table}_rate_home")


def _allocation_functional(context):
    """A home allocation's books figure equals its amount. `record_payment` is untouched until payments
    write each allocation's books figure explicitly, so a row that leaves it out keeps the home rule
    (B equals the amount); only home allocations exist before then, and an explicit value always wins."""
    return context.get_current_parameters().get("amount")


invoice = Table(
    "sales_invoice", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("due_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("outstanding", MoneyText, nullable=False),
    Column("rate", Money, nullable=True),  # units of books currency for one of the invoice's (sales_0008): null home
    Column("functional_currency", String(3), ForeignKey("currency.code", name="fk_sales_invoice_functional"),
           nullable=False),
    Column("functional_total", MoneyText, nullable=False),
    Column("functional_outstanding", MoneyText, nullable=False),
    Column("discount_percent", Money, nullable=True),  # creation path only (sales_0005): the percent, or null
    Column("discount_amount", MoneyText, nullable=True),  # the money off: the fixed amount, or the computed money
    Column("status", String(14), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("submit_operation_key", String(36), nullable=True),
    Column("cancel_operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # An invoice brought in from earlier books keeps its own date, its old number and its origin here, after the
    # table's other columns in the order the migration adds them (the backup format pins this order); the posting
    # date stays the books' date. `opening` marks such a document; `made_by` names what made it. The due date is
    # the document's own and may be before the posting date; no check forbids that.
    Column("original_date", Date, nullable=True),
    Column("old_number", Text, nullable=True),
    Column("opening", Boolean, nullable=False, server_default=false()),
    Column("made_by", Text, nullable=True),
    # The id of the order another program took outside the books, when a made invoice bills it (sales_0020):
    # once per company, so a second invoice for the same order is refused.
    Column("outside_order_id", String(60), nullable=True),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_invoice_customer"),
    UniqueConstraint("company_id", "id", name="uq_sales_invoice_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_invoice_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_invoice_number"),
    UniqueConstraint("operation_key", name="uq_sales_invoice_operation_key"),
    UniqueConstraint("company_id", "outside_order_id", name="uq_sales_invoice_outside_order"),
    UniqueConstraint("submit_operation_key", name="uq_sales_invoice_submit_key"),
    UniqueConstraint("cancel_operation_key", name="uq_sales_invoice_cancel_key"),
    CheckConstraint(INVOICE_STATUS, name="ck_inv_status"),
    *_amount("sales_invoice", "total", "positive"),
    *_amount("sales_invoice", "outstanding", "not_negative"),
    CheckConstraint(rate8_check("rate"), name="ck_sales_invoice_rate"),
    _rate_home("sales_invoice"),
    *_functional("sales_invoice", "functional_total", "positive"),
    *_functional("sales_invoice", "functional_outstanding", "not_negative"),
    *_amount("sales_invoice", "discount_amount", "positive"),
    CheckConstraint(rate_check("discount_percent"), name="ck_sales_invoice_discount_percent_shape"),
    CheckConstraint("discount_percent::numeric < 100", name="ck_sales_invoice_discount_percent_range"),
    # a draft owes nothing: a state rule, so it holds for restored rows too
    CheckConstraint(f"status <> 'draft' OR ({_sign('outstanding', 'zero')})", name="ck_sales_invoice_draft_owes_nothing"),
    # status follows outstanding (the reversal revision, sales_0002; credit notes, sales_0003)
    *[CheckConstraint(check, name=name) for name, check in (
        ("ck_sales_invoice_paid_owes_nothing", "status <> 'paid' OR outstanding::numeric = 0"),
        ("ck_sales_invoice_partly_paid_between",
         "status <> 'partly_paid' OR (outstanding::numeric > 0 AND outstanding::numeric < total::numeric)"),
        ("ck_sales_invoice_submitted_owes", "status <> 'submitted' OR outstanding::numeric > 0"),
        ("ck_sales_invoice_credited_owes_nothing", "status <> 'credited' OR outstanding::numeric = 0"),
        ("ck_sales_invoice_written_off_owes_nothing", "status <> 'written_off' OR outstanding::numeric = 0"),
        ("ck_sales_invoice_cancelled_owes_nothing", "status <> 'cancelled' OR outstanding::numeric = 0"))],
)

def _deduction_or(plain: str, below_zero: str) -> str:
    """A line check that a deduction line (one naming a deposit invoice) passes below zero instead."""
    return (f"(deposit_invoice_id IS NULL AND ({plain})) OR "
            f"(deposit_invoice_id IS NOT NULL AND ({below_zero}))")


LINE_RATE_CHECK = _deduction_or(
    rate_check("rate"), "rate ~ '^-(0|[1-9][0-9]*)(\\.[0-9]{1,4})?$' AND rate ~ '[1-9]'")
LINE_AMOUNT_SIGN_CHECK = _deduction_or(_sign("amount", "positive"), "amount ~ '^-' AND amount ~ '[1-9]'")
# a credit line keeps its amount at zero or above, except the mirror of a deduction line, which is below zero
CREDIT_LINE_RATE_CHECK = LINE_RATE_CHECK
CREDIT_LINE_AMOUNT_SIGN_CHECK = _deduction_or(_sign("amount", "not_negative"), "amount ~ '^-' AND amount ~ '[1-9]'")

invoice_line = Table(
    "sales_invoice_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("item_id", String(36), nullable=True),  # none on a line that names an account instead
    Column("quantity", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("line_no", Integer, nullable=True),  # its place on the invoice, from sales_0003 (older lines: none)
    Column("named_warehouse_id", String(36), nullable=True),  # a stock line's warehouse, as the owner named it
    Column("item_kind", String(8), nullable=True),  # the item's kind when the line was written (older lines: none)
    Column("dimension_set_id", String(36), nullable=True),  # the line's tags, in the core tag store (else none)
    Column("account_id", String(36), nullable=True),  # a line with no item posts here (else none)
    Column("note", Text, nullable=True),  # a line with no item carries its text here (else none)
    # a deduction line names the deposit invoice it takes off; its rate and amount are below zero (sales_0021)
    Column("deposit_invoice_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "invoice_id", "currency"],
                         ["sales_invoice.company_id", "sales_invoice.id", "sales_invoice.currency"],
                         name="fk_sales_invoice_line_invoice"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_sales_invoice_line_item"),
    ForeignKeyConstraint(["company_id", "dimension_set_id"], ["dimension_set.company_id", "dimension_set.id"],
                         name="fk_sales_invoice_line_dimension_set"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_sales_invoice_line_account"),
    ForeignKeyConstraint(["company_id", "deposit_invoice_id"], ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_invoice_line_deposit_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_invoice_line_company_id"),
    CheckConstraint(rate_check("quantity"), name="ck_sales_invoice_line_quantity"),
    CheckConstraint(LINE_RATE_CHECK, name="ck_sales_invoice_line_rate"),
    CheckConstraint(scale_check("amount", "currency"), name="ck_sales_invoice_line_amount_scale"),
    CheckConstraint(LINE_AMOUNT_SIGN_CHECK, name="ck_sales_invoice_line_amount_sign"),
    CheckConstraint("item_id IS NOT NULL OR account_id IS NOT NULL",
                    name="ck_sales_invoice_line_item_or_account"),
)

payment = Table(
    "sales_payment", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("unallocated", MoneyText, nullable=False),
    Column("rate", Money, nullable=True),  # units of books currency for one of the payment's (sales_0008)
    Column("method", String(60), nullable=True),
    Column("reference", Text, nullable=True),
    Column("status", String(12), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("cancel_operation_key", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_payment_customer"),
    UniqueConstraint("company_id", "id", name="uq_sales_payment_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_payment_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_payment_number"),
    UniqueConstraint("operation_key", name="uq_sales_payment_operation_key"),
    UniqueConstraint("cancel_operation_key", name="uq_sales_payment_cancel_key"),
    CheckConstraint(PAYMENT_STATUS, name="ck_pay_status"),
    *_amount("sales_payment", "amount", "positive"),
    *_amount("sales_payment", "unallocated", "not_negative"),
    CheckConstraint(rate8_check("rate"), name="ck_sales_payment_rate"),
)

allocation = Table(
    "sales_payment_allocation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("payment_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("functional_amount", MoneyText, nullable=False, default=_allocation_functional),
    ForeignKeyConstraint(["company_id", "payment_id", "currency"],
                         ["sales_payment.company_id", "sales_payment.id", "sales_payment.currency"],
                         name="fk_sales_allocation_payment"),
    ForeignKeyConstraint(["company_id", "invoice_id", "currency"],
                         ["sales_invoice.company_id", "sales_invoice.id", "sales_invoice.currency"],
                         name="fk_sales_allocation_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_allocation_company_id"),
    *_amount("sales_payment_allocation", "amount", "positive"),
    CheckConstraint(sign_check("functional_amount", "positive"),
                    name="ck_sales_payment_allocation_functional_amount_sign"),
)

# ---------------------------------------------------------------- stock-backed documents (sales_0003)
# A warehouse or stock entry is the stock plugin's id, kept as the stock service returned it: sales never reads a
# stock table, and its dependency on stock is optional, so there is no key into one.

def _line_key(table: str, column: str, target: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["company_id", column], [f"{target}.company_id", f"{target}.id"],
                                name=f"fk_{table}_{column.removesuffix('_id')}")


def _stock_cost(table: str, issued: bool = True, stocked: bool = True) -> list:
    """What moved, at what cost, and the stock entry; an issue also keeps its line on the stock voucher, which a
    return names to come back against. A line that need not move stock (`stocked` false) may have no entry."""
    return [Column("quantity", Qty, nullable=False), Column("cost", MoneyText, nullable=False),
            Column("stock_entry_id", String(36), nullable=not stocked),
            *([Column("stock_line", Integer, nullable=not stocked)] if issued else []),
            CheckConstraint(rate_check("quantity"), name=f"ck_{table}_quantity"), *_amount(table, "cost", "not_negative")]


invoice_issue = Table(  # where each stock line of an invoice was taken from, at its submission
    "sales_invoice_issue", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("invoice_line_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    *_stock_cost("sales_invoice_issue"),
    _line_key("sales_invoice_issue", "invoice_line_id", "sales_invoice_line"),
    UniqueConstraint("company_id", "id", name="uq_sales_invoice_issue_company_id"),
    UniqueConstraint("invoice_line_id", name="uq_sales_invoice_issue_line"),
)

order = Table(
    "sales_order", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("delivery_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("status", String(16), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("revision", Integer, nullable=False, server_default="1"),
    Column("cancelled_at", Date, nullable=True),
    Column("ship_to_address_id", String(36), nullable=True),
    Column("discount_percent", Money, nullable=True),
    Column("discount_amount", MoneyText, nullable=True),
    Column("import_ref", String(60), nullable=True),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_order_customer"),
    ForeignKeyConstraint(["company_id", "ship_to_address_id"],
                         ["sales_customer_address.company_id", "sales_customer_address.id"],
                         name="fk_sales_order_ship_to"),
    UniqueConstraint("company_id", "id", name="uq_sales_order_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_order_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_order_number"),
    UniqueConstraint("operation_key", name="uq_sales_order_operation_key"),
    CheckConstraint(ORDER_STATUS, name="ck_sales_order_status"),
    CheckConstraint("revision >= 1", name="ck_sales_order_revision"),
    *_amount("sales_order", "total", "positive"),
    *_amount("sales_order", "discount_amount", "positive"),
    CheckConstraint(rate_check("discount_percent"), name="ck_sales_order_discount_percent_shape"),
    CheckConstraint("discount_percent::numeric < 100", name="ck_sales_order_discount_percent_range"),
)

order_line = Table(
    "sales_order_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("quantity", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("revision", Integer, nullable=False, server_default="1"),
    Column("delivered_before_move", Qty, nullable=False, server_default="0"),
    # whether the customer's price list gave the rate: "yes", "no", or empty on a line made before the mark (sales_0025)
    Column("listed", String(3), nullable=True),
    ForeignKeyConstraint(["company_id", "order_id", "currency"],
                         ["sales_order.company_id", "sales_order.id", "sales_order.currency"],
                         name="fk_sales_order_line_order"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_sales_order_line_item"),
    UniqueConstraint("company_id", "id", name="uq_sales_order_line_company_id"),
    UniqueConstraint("order_id", "revision", "line_no", name="uq_sales_order_line_no"),
    CheckConstraint(rate_check("quantity"), name="ck_sales_order_line_quantity"),
    CheckConstraint(rate_check("rate"), name="ck_sales_order_line_rate"),
    CheckConstraint("revision >= 1", name="ck_sales_order_line_revision"),
    CheckConstraint("listed IS NULL OR listed IN ('yes', 'no')", name="ck_sales_order_line_listed"),
    CheckConstraint(_qty0_check("delivered_before_move"), name="ck_sales_order_line_pre_move_shape"),
    CheckConstraint(_sign("delivered_before_move", "not_negative"),
                    name="ck_sales_order_line_pre_move_sign"),
    *_amount("sales_order_line", "amount", "positive"),
)

delivery = Table(
    "sales_delivery", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    _line_key("sales_delivery", "order_id", "sales_order"),
    UniqueConstraint("company_id", "id", name="uq_sales_delivery_company_id"),
    UniqueConstraint("company_id", "number", name="uq_sales_delivery_number"),
    UniqueConstraint("operation_key", name="uq_sales_delivery_operation_key"),
)

delivery_line = Table(
    "sales_delivery_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("delivery_id", String(36), nullable=False),
    Column("order_line_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("warehouse_id", String(36), nullable=True),  # none for a service line
    *_stock_cost("sales_delivery_line", stocked=False),
    _line_key("sales_delivery_line", "delivery_id", "sales_delivery"),
    _line_key("sales_delivery_line", "order_line_id", "sales_order_line"),
    UniqueConstraint("company_id", "id", name="uq_sales_delivery_line_company_id"),
)

invoice_delivery = Table(  # the delivery lines an invoice line made from an order covers, oldest delivery first
    "sales_invoice_delivery", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("invoice_line_id", String(36), nullable=False),
    Column("delivery_line_id", String(36), nullable=False),
    Column("quantity", Qty, nullable=False),
    _line_key("sales_invoice_delivery", "invoice_line_id", "sales_invoice_line"),
    _line_key("sales_invoice_delivery", "delivery_line_id", "sales_delivery_line"),
    UniqueConstraint("company_id", "id", name="uq_sales_invoice_delivery_company_id"),
    CheckConstraint(rate_check("quantity"), name="ck_sales_invoice_delivery_quantity"),
)

credit_note = Table(
    "sales_credit_note", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total", MoneyText, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "invoice_id", "currency"],
                         ["sales_invoice.company_id", "sales_invoice.id", "sales_invoice.currency"],
                         name="fk_sales_credit_note_invoice"),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_credit_note_customer"),
    UniqueConstraint("company_id", "id", name="uq_sales_credit_note_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_credit_note_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_credit_note_number"),
    UniqueConstraint("operation_key", name="uq_sales_credit_note_operation_key"),
    *_amount("sales_credit_note", "total", "positive"),
)

credit_note_line = Table(
    "sales_credit_note_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("credit_note_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("invoice_line_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=True),  # none on a line that goes back by amount to its own account
    Column("quantity", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("account_id", String(36), nullable=True),  # a line with no item goes back to this account (sales_0024)
    Column("note", Text, nullable=True),  # a line with no item carries its text here (sales_0024)
    # the mirror of a deduction line: names the deposit invoice it puts back; its rate and amount are below zero
    Column("deposit_invoice_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "credit_note_id", "currency"],
                         ["sales_credit_note.company_id", "sales_credit_note.id", "sales_credit_note.currency"],
                         name="fk_sales_credit_note_line_note"),
    _line_key("sales_credit_note_line", "invoice_line_id", "sales_invoice_line"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_sales_credit_note_line_item"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_sales_credit_note_line_account"),
    ForeignKeyConstraint(["company_id", "deposit_invoice_id"], ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_credit_note_line_deposit_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_credit_note_line_company_id"),
    UniqueConstraint("credit_note_id", "line_no", name="uq_sales_credit_note_line_no"),
    CheckConstraint(rate_check("quantity"), name="ck_sales_credit_note_line_quantity"),
    CheckConstraint(CREDIT_LINE_RATE_CHECK, name="ck_sales_credit_note_line_rate"),
    CheckConstraint(scale_check("amount", "currency"), name="ck_sales_credit_note_line_amount_scale"),
    CheckConstraint(CREDIT_LINE_AMOUNT_SIGN_CHECK, name="ck_sales_credit_note_line_amount_sign"),
    CheckConstraint("item_id IS NOT NULL OR account_id IS NOT NULL",
                    name="ck_sales_credit_note_line_item_or_account"),
)

credit_note_return = Table(  # each part of a credit line's stock, against the issue it came from, at that cost
    "sales_credit_note_return", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("credit_note_line_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("original_voucher_type", String(40), nullable=False),
    Column("original_voucher_id", String(36), nullable=False),
    Column("original_line", Integer, nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    *_stock_cost("sales_credit_note_return", issued=False),
    _line_key("sales_credit_note_return", "credit_note_line_id", "sales_credit_note_line"),
    UniqueConstraint("company_id", "id", name="uq_sales_credit_note_return_company_id"),
)

order_revision = Table(  # the header a change replaced, so an old revision stays readable
    "sales_order_revision", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("delivery_date", Date, nullable=False),
    Column("discount_percent", Money, nullable=True),
    Column("discount_amount", MoneyText, nullable=True),
    Column("total", MoneyText, nullable=False),
    Column("ship_to_address_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "order_id", "currency"],
                         ["sales_order.company_id", "sales_order.id", "sales_order.currency"],
                         name="fk_sales_order_revision_order"),
    ForeignKeyConstraint(["company_id", "ship_to_address_id"],
                         ["sales_customer_address.company_id", "sales_customer_address.id"],
                         name="fk_sales_order_revision_ship_to"),
    UniqueConstraint("company_id", "id", name="uq_sales_order_revision_company_id"),
    UniqueConstraint("order_id", "revision", name="uq_sales_order_revision_no"),
    UniqueConstraint("operation_key", name="uq_sales_order_revision_operation_key"),
    CheckConstraint("revision >= 1", name="ck_sales_order_revision_revision"),
    *_amount("sales_order_revision", "total", "positive"),
    *_amount("sales_order_revision", "discount_amount", "positive"),
    CheckConstraint(rate_check("discount_percent"), name="ck_sales_order_revision_discount_percent_shape"),
    CheckConstraint("discount_percent::numeric < 100", name="ck_sales_order_revision_discount_percent_range"),
)

price_list = Table(
    "sales_price_list", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(140), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_sales_price_list_company_id"),
    UniqueConstraint("company_id", "name", name="uq_sales_price_list_name"),
    CheckConstraint("btrim(name) <> ''", name="ck_sales_price_list_name"),
)

item_price = Table(
    "sales_item_price", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("price_list_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("rate", MoneyText, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "price_list_id"],
                         ["sales_price_list.company_id", "sales_price_list.id"],
                         name="fk_sales_item_price_price_list"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_sales_item_price_item"),
    UniqueConstraint("company_id", "id", name="uq_sales_item_price_company_id"),
    UniqueConstraint("price_list_id", "item_id", name="uq_sales_item_price_pair"),
    CheckConstraint(rate_check("rate"), name="ck_sales_item_price_rate_shape"),
    CheckConstraint(_sign("rate", "positive"), name="ck_sales_item_price_rate_sign"),
)

customer_price = Table(
    "sales_customer_price", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("price_list_id", String(36), nullable=False),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_customer_price_customer"),
    ForeignKeyConstraint(["company_id", "price_list_id"],
                         ["sales_price_list.company_id", "sales_price_list.id"],
                         name="fk_sales_customer_price_price_list"),
    UniqueConstraint("company_id", "id", name="uq_sales_customer_price_company_id"),
    UniqueConstraint("company_id", "customer_id", name="uq_sales_customer_price_customer"),
)

return_ = Table(
    "sales_return", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("delivery_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("total_cost", MoneyText, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    _line_key("sales_return", "delivery_id", "sales_delivery"),
    UniqueConstraint("company_id", "id", name="uq_sales_return_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_return_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_return_number"),
    UniqueConstraint("operation_key", name="uq_sales_return_operation_key"),
    *_amount("sales_return", "total_cost", "not_negative"),
)

return_line = Table(
    "sales_return_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("return_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("delivery_line_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("cost", MoneyText, nullable=False),
    Column("entry_id", String(36), nullable=False),
    _line_key("sales_return_line", "return_id", "sales_return"),
    _line_key("sales_return_line", "delivery_line_id", "sales_delivery_line"),
    UniqueConstraint("company_id", "id", name="uq_sales_return_line_company_id"),
    UniqueConstraint("return_id", "line_no", name="uq_sales_return_line_no"),
    CheckConstraint("line_no > 0", name="ck_sales_return_line_no"),
    CheckConstraint(rate_check("qty"), name="ck_sales_return_line_qty"),
    CheckConstraint(_sign("cost", "not_negative"), name="ck_sales_return_line_cost_sign"),
)

STOCK_TABLES = (invoice_issue, order, order_line, delivery, delivery_line, invoice_delivery, credit_note,
                credit_note_line, credit_note_return, order_revision, price_list, item_price, customer_price,
                return_, return_line)

# Ownership is a mark on each table (plugin interface: not inferred from import order).
for _table in (invoice, invoice_line, payment, allocation, *STOCK_TABLES):
    _table.info["owner"] = "sales"
    _table.info["runtime"] = APPEND  # the PostgreSQL runtime role's privileges
invoice.info["runtime"] = Runtime(insert=True, update=("status", "outstanding", "functional_outstanding",
                                                       "submit_operation_key", "cancel_operation_key"))
payment.info["runtime"] = Runtime(insert=True, update=("status", "cancel_operation_key",
                                                       "unallocated"))  # a reversal (sales_0002), a refund (sales_0007)
order.info["runtime"] = Runtime(insert=True, update=("status", "cancelled_at"))  # delivered, invoiced, cancelled

discount = Table(
    "sales_invoice_discount", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("reason", String(140), nullable=True),
    Column("posting_date", Date, nullable=False),
    Column("operation_key", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "invoice_id", "currency"],
                         ["sales_invoice.company_id", "sales_invoice.id", "sales_invoice.currency"],
                         name="fk_sales_discount_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_discount_company_id"),
    UniqueConstraint("operation_key", name="uq_sales_discount_operation_key"),
    *_amount("sales_invoice_discount", "amount", "positive"),
    info={"owner": "sales", "runtime": APPEND},
)

writeoff = Table(
    "sales_write_off", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("account", String(20), nullable=False),
    Column("reason", String(140), nullable=True),
    Column("posting_date", Date, nullable=False),
    Column("operation_key", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "invoice_id", "currency"],
                         ["sales_invoice.company_id", "sales_invoice.id", "sales_invoice.currency"],
                         name="fk_sales_write_off_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_write_off_company_id"),
    UniqueConstraint("operation_key", name="uq_sales_write_off_operation_key"),
    *_amount("sales_write_off", "amount", "positive"),
    info={"owner": "sales", "runtime": APPEND},
)

refund = Table(
    "sales_refund", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("bank_account_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("method", String(60), nullable=True),
    Column("reference", Text, nullable=True),
    Column("status", String(12), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_refund_customer"),
    ForeignKeyConstraint(["company_id", "bank_account_id"], ["account.company_id", "account.id"],
                         name="fk_sales_refund_bank"),
    UniqueConstraint("company_id", "id", name="uq_sales_refund_company_id"),
    UniqueConstraint("company_id", "id", "currency", name="uq_sales_refund_currency_key"),
    UniqueConstraint("company_id", "number", name="uq_sales_refund_number"),
    UniqueConstraint("operation_key", name="uq_sales_refund_operation_key"),
    CheckConstraint(PAYMENT_STATUS, name="ck_refund_status"),
    *_amount("sales_refund", "amount", "positive"),
    info={"owner": "sales", "runtime": APPEND},
)

refund_allocation = Table(
    "sales_refund_allocation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("refund_id", String(36), nullable=False),
    Column("payment_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("invoice_id", String(36), nullable=True),  # the invoice this part stands on; none = from money ahead
    ForeignKeyConstraint(["company_id", "refund_id", "currency"],
                         ["sales_refund.company_id", "sales_refund.id", "sales_refund.currency"],
                         name="fk_sales_refund_allocation_refund"),
    ForeignKeyConstraint(["company_id", "payment_id", "currency"],
                         ["sales_payment.company_id", "sales_payment.id", "sales_payment.currency"],
                         name="fk_sales_refund_allocation_payment"),
    ForeignKeyConstraint(["company_id", "invoice_id"], ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_refund_allocation_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_refund_allocation_company_id"),
    UniqueConstraint("refund_id", "payment_id", "invoice_id", name="uq_sales_refund_allocation_item",
                     postgresql_nulls_not_distinct=True),
    *_amount("sales_refund_allocation", "amount", "positive"),
    info={"owner": "sales", "runtime": APPEND},
)

opening_allocation = Table(
    "customer_opening_allocation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("payment_id", String(36), nullable=False),
    Column("receivable_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("amount", MoneyText, nullable=False),
    ForeignKeyConstraint(["company_id", "payment_id", "currency"],
                         ["sales_payment.company_id", "sales_payment.id", "sales_payment.currency"],
                         name="fk_opening_allocation_payment"),
    ForeignKeyConstraint(["company_id", "receivable_id", "currency"],
                         ["customer_opening_receivable.company_id", "customer_opening_receivable.id",
                          "customer_opening_receivable.currency"], name="fk_opening_allocation_receivable"),
    UniqueConstraint("payment_id", "receivable_id", name="uq_opening_allocation_item"),
    *_amount("customer_opening_allocation", "amount", "positive"),
    info={"owner": "sales", "runtime": APPEND},
)

# A deposit asked on an open quote: its invoice and the quote it was asked on (sales_0021). The quote lives in
# the quotes plugin's table, so `estimate_id` keeps no key, as the quote's conversion record keeps none to the
# invoice. A cancelled deposit invoice leaves the netting; its row stays.
invoice_deposit = Table(
    "sales_invoice_deposit", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("estimate_id", String(36), nullable=False),
    Column("percent", Money, nullable=True),  # the percent of the quote total asked, else none (an amount)
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "invoice_id"], ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_invoice_deposit_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_invoice_deposit_company_id"),
    UniqueConstraint("company_id", "invoice_id", name="uq_sales_invoice_deposit_invoice"),
    CheckConstraint(rate_check("percent"), name="ck_sales_invoice_deposit_percent_shape"),
    CheckConstraint("percent::numeric < 100", name="ck_sales_invoice_deposit_percent_range"),
    Index("ix_sales_invoice_deposit_estimate", "company_id", "estimate_id"),
    info={"owner": "sales", "runtime": APPEND},
)
