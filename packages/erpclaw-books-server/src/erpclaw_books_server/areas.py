"""The tool areas of the loader: the area table, the core, and the index lines.

With the loader on (``ERPCLAW_BOOKS_LOADER=on``), the tool list holds the
core, the areas a person has loaded, the status tool, and the loader
``load_tools``. The loader's description is the index: one line for each
area that has offered tools that are not loaded. The model loads one area
by its name. The model chooses the area; the server reads only the area
name, the tool name of a call, and code fields of the books' answers.

Pure functions over the plugin registry: no database, and no owner words.
A tool that the table does not name (a new plugin, a later tool) gets its
plugin's name as its area, and the plugin's title and ``adds`` sentence as
the words of its index line, so no offered tool is ever invisible.
"""
from __future__ import annotations

from collections.abc import Iterable

from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY

#: Always in the list when the door offers them: the wide read, the read of
#: one figure, and the path "it is not there, a plugin adds it".
CORE = ("get_report", "get_metric", "switch_on_plugin", "list_plugins")

#: The areas: the key, what it is for in the owner's words, and its tools.
AREAS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("invoices", "invoices, credit notes, customer payments and refunds, files on a document",
     ("create_invoice", "submit_invoice", "cancel_invoice", "list_invoices", "email_invoice",
      "apply_invoice_discount", "write_off_invoice", "create_credit_note",
      "get_invoice_document", "record_payment", "reverse_payment", "refund_customer",
      "attach_files", "list_attachments", "remove_attachment", "resend_message")),
    ("customers_items", "customers and the items you sell",
     ("add_customer", "change_customer", "list_customers", "set_billing_address",
      "get_customer_statement", "add_item", "change_item", "list_items")),
    ("quotes_orders", "quotes (estimates) and sales orders",
     ("create_estimate", "change_estimate", "get_estimate", "list_estimates", "email_estimate",
      "convert_estimate", "get_estimate_document", "create_sales_order", "deliver_order")),
    ("recurring", "invoices that repeat on a schedule",
     ("create_recurring_invoice", "change_recurring_invoice", "end_recurring_invoice",
      "pause_recurring_invoice", "resume_recurring_invoice", "skip_recurring_run",
      "list_recurring_invoices", "list_due_invoices", "make_due_invoices")),
    ("reminders", "payment reminders",
     ("send_due_reminders", "send_payment_reminder", "set_reminder_plan", "stop_reminders",
      "resume_reminders", "list_due_reminders")),
    ("purchases", "suppliers, their bills, expenses and payments to suppliers",
     ("record_bill", "submit_bill", "cancel_bill", "delete_draft_bill", "list_bills",
      "record_expense", "pay_supplier", "reverse_supplier_payment", "add_supplier",
      "change_supplier", "list_suppliers")),
    ("stock", "goods received, stock counts and write-offs",
     ("record_goods_received", "reverse_goods_received", "record_opening_stock",
      "record_stock_count", "write_off_stock", "cancel_stock_movement")),
    ("bank", "bank and cash accounts, statements, reconciling, transfers",
     ("add_bank_account", "add_cash_account", "import_statement", "list_statements",
      "reconcile_account", "explain_difference", "record_transfer")),
    ("tax", "tax rates, tax-exempt customers, payments to the tax office",
     ("add_tax_rate", "change_tax_rate", "list_tax_rates", "record_tax_payment",
      "record_tax_refund", "reverse_tax_payment", "set_customer_tax_exempt")),
    ("ledger", "journal entries, the chart of accounts, ledger lines, exchange rates",
     ("record_journal", "add_account", "list_accounts", "list_transactions",
      "recategorize_transaction", "set_exchange_rate", "get_exchange_rate")),
    ("year_end", "year end, locked periods, the export for the tax preparer",
     ("close_year", "lock_periods", "open_fiscal_year", "run_year_end_checklist",
      "export_books")),
    ("tags", "tags such as department or project on ledger lines",
     ("add_dimension_kind", "add_dimension_value", "freeze_dimension_value",
      "list_dimensions", "list_tagged_lines")),
    ("company", "company set-up: profile, people, opening balances",
     ("set_up_company", "set_company_profile", "add_person", "record_opening_position")),
)

#: The first lines of the loader's description; the index lines follow.
INTRO = ("Load more books tools. These books have more tools than your tool list shows. "
         "Each line below is one area: its name, what it is for, and its tools. "
         "These tools are in these books and are not loaded. "
         "When a tool below fits what the person asks, call load_tools with the name of "
         "its area. The tools of that area are in your tool list in your next step: then "
         "call the tool that fits. Do not call a tool below before you load its area. "
         "Loading changes nothing in the books and needs no card.")

_KEYS = tuple(key for key, _purpose, _tools in AREAS)
_PURPOSE = {key: purpose for key, purpose, _tools in AREAS}
_PLACE = {tool: (key, index) for key, _purpose, tools in AREAS
          for index, tool in enumerate(tools)}


def area_of(name: object) -> str | None:
    """The area of one action: its row of the table, else its plugin's name.

    None for a core tool and for a name that is no action.
    """
    if not isinstance(name, str) or name in CORE:
        return None
    if name in _PLACE:
        return _PLACE[name][0]
    return REGISTRY.contract_plugin.get(name)


def purpose_of(area: str) -> str:
    """What an area is for: the table's words, else the plugin's title and
    its ``adds`` sentence. Empty when the plugin names neither."""
    if area in _PURPOSE:
        return _PURPOSE[area]
    plugin = REGISTRY.plugins.get(area)
    parts = [part.strip().rstrip(".") for part in
             (getattr(plugin, "title", ""), getattr(plugin, "adds", "")) if part and part.strip()]
    return ". ".join(parts)


def _offerable(name: str) -> bool:
    """An action that some person can be offered: not planned, never held back."""
    contract = REGISTRY.contracts.get(name)
    return contract is not None and not contract.planned and name not in NOT_OFFERED


def known_areas() -> list[str]:
    """Every area: the table's, then each plugin area of an offerable action
    that the table does not name, in the registry's order."""
    out = list(_KEYS)
    for name in REGISTRY.contracts:
        area = area_of(name)
        if area is not None and area not in out and _offerable(name):
            out.append(area)
    return out


def plugin_areas(plugin: object) -> list[str]:
    """The areas of one plugin's offerable actions (none for core tools)."""
    out: list[str] = []
    for name, owner in REGISTRY.contract_plugin.items():
        area = area_of(name)
        if owner == plugin and area is not None and area not in out and _offerable(name):
            out.append(area)
    return out


def group(names: Iterable[str]) -> dict[str, list[str]]:
    """The offered names that are not core, by area, in the index's order:
    the table's areas and tools first, then the other areas and tools in
    the registry's order."""
    registry = {name: index for index, name in enumerate(REGISTRY.contracts)}
    keys = {key: index for index, key in enumerate(_KEYS)}
    found: dict[str, list[str]] = {}
    for name in names:
        area = area_of(name)
        if area is not None:
            found.setdefault(area, []).append(name)

    def tool_order(name: str) -> tuple[int, int]:
        place = _PLACE.get(name)
        return (0, place[1]) if place else (1, registry.get(name, len(registry)))

    def area_order(area: str) -> tuple[int, int]:
        if area in keys:
            return (0, keys[area])
        first = min(registry.get(name, len(registry)) for name in found[area])
        return (1, first)

    return {area: sorted(found[area], key=tool_order) for area in sorted(found, key=area_order)}


def index_line(area: str, tools: Iterable[str]) -> str:
    """One line of the index: the area, what it is for, and its tools."""
    purpose = purpose_of(area)
    head = f"{area} ({purpose})" if purpose else area
    return f"{head}: {', '.join(tools)}"


def loader_description(lines: Iterable[str]) -> str:
    """The loader's description: the first sentences, then the index lines."""
    return "\n".join([INTRO, *lines])
