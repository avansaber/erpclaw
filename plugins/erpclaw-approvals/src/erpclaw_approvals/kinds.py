"""The kind of document each write makes: a rule for one write holds every write of its kind.

A rule names a write by its action name, and it holds for the kind of document that write makes: a rule for
create_invoice holds for each action that makes or submits an invoice (from a quote, project time, a service visit,
a repeating invoice, the online shop, the till, a deposit, a draft, the move-in). An action that makes more than one
kind of document (a bank line can be an expense, a payment or a transfer) is held by the rules of each of them.

The table lives here, in code: the rules in the books keep their action names, so a rule that stands today counts
wider at once. A write of an app from outside is its own kind. A write that is in no kind stands alone, with its
reason; a test walks every write that states an amount and fails on one that is in neither.
"""
from __future__ import annotations

from erpclaw_core import masters

INVOICES = "invoices"
BILLS = "bills"
PAYMENTS_IN = "payments received"
SUPPLIER_PAYMENTS = "supplier payments"
CREDIT_NOTES = "credit notes"
REFUNDS = "refunds"
EXPENSES = "expenses"
JOURNALS = "journal entries"
TRANSFERS = "transfers"
BANK_LINES = "bank line entries"
PURCHASE_ORDERS = "purchase orders"
SALES_ORDERS = "sales orders"
GOODS_RECEIVED = "goods received"
OPENING_STOCK = "opening stock"
STOCK_COUNTS = "stock counts"
OPENING_BALANCES = "opening balances"

# The words of each kind on a rule's card: what the rule holds.
WORDS = {
    INVOICES: "invoices, also from quotes, sales orders, project time, service visits, repeating invoices, deposits, "
              "the online shop, the till, drafts and the move-in",
    BILLS: "supplier bills, also from drafts and the move-in",
    PAYMENTS_IN: "payments received, also from bank lines, card providers, the till and the online shop",
    SUPPLIER_PAYMENTS: "payments to suppliers, also from bank lines",
    CREDIT_NOTES: "credit notes, also discounts on an invoice and write-offs",
    REFUNDS: "refunds to customers, also card refunds, returns at the till and refunds of the online shop",
    EXPENSES: "expenses, also from bank lines",
    JOURNALS: ("journal entries, also from bank lines, cleared bank items and the move-in sign-off; also a posting "
               "moved to another account"),
    TRANSFERS: "transfers between accounts, also from bank lines and card payouts",
    BANK_LINES: "entries for bank statement lines",
    PURCHASE_ORDERS: "purchase orders, also from reorder proposals, their changes and the move-in",
    SALES_ORDERS: "sales orders, also their changes and the move-in",
    GOODS_RECEIVED: "goods received, also against purchase orders",
    OPENING_STOCK: "opening stock, also from the move-in",
    STOCK_COUNTS: "stock counts, also from count sheets",
    OPENING_BALANCES: "opening balances, also from the move-in",
}

# From an action to the kinds of document it makes: the kind its own rules are for first, then each other kind
# whose rules hold it too.
KINDS: dict[str, tuple[str, ...]] = {
    "create_invoice": (INVOICES,),
    "submit_invoice": (INVOICES,),
    "convert_estimate": (INVOICES,),
    "bill_project_time": (INVOICES,),
    "bill_service_visit": (INVOICES,),
    "make_due_invoices": (INVOICES,),
    "request_deposit": (INVOICES,),
    "import_movein_open_invoices": (INVOICES,),
    "post_shop_orders": (INVOICES, PAYMENTS_IN),
    "record_counter_sale": (INVOICES, PAYMENTS_IN),
    "record_bill": (BILLS,),
    "submit_bill": (BILLS,),
    "import_movein_open_bills": (BILLS,),
    "record_payment": (PAYMENTS_IN,),
    "post_provider_results": (PAYMENTS_IN, REFUNDS, TRANSFERS),
    "pay_supplier": (SUPPLIER_PAYMENTS,),
    "create_credit_note": (CREDIT_NOTES,),
    "apply_invoice_discount": (CREDIT_NOTES,),  # each lowers what a customer owes, as a credit note does
    "write_off_invoice": (CREDIT_NOTES,),
    "return_counter_sale": (CREDIT_NOTES, REFUNDS),
    "post_shop_refunds": (CREDIT_NOTES, REFUNDS),
    "refund_customer": (REFUNDS,),
    "record_hand_paid_refund": (REFUNDS,),
    "record_expense": (EXPENSES,),
    "record_journal": (JOURNALS,),
    "clear_bank_item": (JOURNALS,),
    "movein_sign_off": (JOURNALS,),
    "recategorize_transaction": (JOURNALS,),  # it posts a journal entry of the same number series
    "record_transfer": (TRANSFERS,),
    "post_line_entry": (BANK_LINES, EXPENSES, PAYMENTS_IN, SUPPLIER_PAYMENTS, TRANSFERS, JOURNALS),
    "create_purchase_order": (PURCHASE_ORDERS,),
    "change_purchase_order": (PURCHASE_ORDERS,),
    "order_from_proposals": (PURCHASE_ORDERS,),
    "import_movein_open_purchase_order": (PURCHASE_ORDERS,),
    "create_sales_order": (SALES_ORDERS,),
    "change_sales_order": (SALES_ORDERS,),
    "import_movein_open_order": (SALES_ORDERS,),
    "record_goods_received": (GOODS_RECEIVED,),
    "receive_purchase_order": (GOODS_RECEIVED,),
    "record_opening_stock": (OPENING_STOCK,),
    "import_movein_stock": (OPENING_STOCK,),
    "record_stock_count": (STOCK_COUNTS,),
    "record_count_sheet": (STOCK_COUNTS,),
    "record_opening_position": (OPENING_BALANCES,),
    "import_movein_balances": (OPENING_BALANCES,),
}

UNDO = "it takes back one posted entry, so its rules are its own"
ONE_WAY = "no other action makes this entry"
# The writes that state an amount and are in no kind: each is its own kind, for this reason.
STANDS_ALONE: dict[str, tuple[str, ...]] = {
    UNDO: ("reverse_supplier_payment", "reverse_expense", "reverse_depreciation", "reverse_asset_disposal",
           "reverse_journal", "cancel_service_visit", "unbuild_kit", "cancel_work_order", "reverse_pay_run",
           "unlink_pay_run_payment", "cancel_bill", "cancel_purchase_receipt", "cancel_invoice", "reverse_payment",
           "reverse_credit_note", "reverse_discount", "reverse_write_off", "reverse_refund", "cancel_sales_order",
           "reverse_goods_received", "cancel_stock_movement", "reverse_landed_cost", "reverse_tax_payment",
           "reverse_transfer"),
    ONE_WAY: ("revalue_open_balances", "post_depreciation", "dispose_asset", "issue_service_visit_parts", "build_kit",
              "complete_work_order", "import_pay_run", "link_pay_run_payment", "close_till_session",
              "deliver_order", "record_sales_return",
              "record_supplier_credit", "return_to_supplier", "write_off_stock", "add_landed_cost", "move_stock",
              "record_tax_payment", "record_tax_refund", "close_year"),
}

_MAKING_VERBS = ("record", "create", "submit", "make")


def _ours(action: str) -> bool:
    """Whether the action is a write of an app of this engine's publisher: an app from outside is its own kind."""
    from erpclaw_core.manifest import PUBLISHER
    from erpclaw_core.plugins import REGISTRY

    plugin = REGISTRY.plugins.get(REGISTRY.contract_plugin.get(action, ""))
    return plugin is not None and plugin.manifest.publisher == PUBLISHER


def kinds_of(action: str) -> tuple[str, ...]:
    """The kinds of document an action makes, its own first; an action in no kind is its own."""
    return KINDS[action] if action in KINDS and _ours(action) else (action,)


def own_kind(action: str) -> str:
    """The kind a rule named by this action is for."""
    return kinds_of(action)[0]


def rule_documents(action: str) -> set[str]:
    """The action names whose rules hold a card of this action: those whose own kind it makes, and itself."""
    kinds = set(kinds_of(action))
    return {action, *(name for name in KINDS if own_kind(name) in kinds)}


def siblings(action: str) -> set[str]:
    """The action names whose rules are for the same kind as this action's rules, itself included."""
    kind = own_kind(action)
    return {action, *(name for name in KINDS if own_kind(name) == kind)}


def document_label(contract_name: str) -> str:
    """The words for a write's documents, from its contract name: "record_bill" gives "bills"."""
    words = contract_name.split("_")
    if len(words) > 1 and words[0] in _MAKING_VERBS:
        words = words[1:]
    last = words[-1]
    if not last.endswith(("s", "ed")):
        words[-1] = masters.regular_plural(last)
    return " ".join(words)


def label(action: str) -> str:
    """The short words of the kind a rule named by this action is for: "invoices", "bills"."""
    kind = own_kind(action)
    return kind if kind in WORDS else document_label(action)


def words(action: str) -> str:
    """What a rule named by this action holds, in words for its card."""
    kind = own_kind(action)
    return WORDS[kind] if kind in WORDS else f"{document_label(action)} only"
