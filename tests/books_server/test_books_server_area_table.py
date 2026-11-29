"""The area table, the core, the index words, and the loader's input.

The loader's tests of the table,
and the index words.
"""
from __future__ import annotations

from erpclaw_books_server import areas
from erpclaw_books_server.tools import LOADER_TOOL, loader_tool_def
from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY, load_plugins

#: The loader's description, with all 13 lines.
DESIGN_INDEX = """\
Load more books tools. These books have more tools than your tool list shows. Each line below is one area: its name, what it is for, and its tools. These tools are in these books and are not loaded. When a tool below fits what the person asks, call load_tools with the name of its area. The tools of that area are in your tool list in your next step: then call the tool that fits. Do not call a tool below before you load its area. Loading changes nothing in the books and needs no card.
invoices (invoices, credit notes, customer payments and refunds, files on a document): create_invoice, submit_invoice, cancel_invoice, list_invoices, email_invoice, apply_invoice_discount, write_off_invoice, create_credit_note, get_invoice_document, record_payment, reverse_payment, refund_customer, attach_files, list_attachments, remove_attachment, resend_message
customers_items (customers and the items you sell): add_customer, change_customer, list_customers, set_billing_address, get_customer_statement, add_item, change_item, list_items
quotes_orders (quotes (estimates) and sales orders): create_estimate, change_estimate, get_estimate, list_estimates, email_estimate, convert_estimate, get_estimate_document, create_sales_order, deliver_order
recurring (invoices that repeat on a schedule): create_recurring_invoice, change_recurring_invoice, end_recurring_invoice, pause_recurring_invoice, resume_recurring_invoice, skip_recurring_run, list_recurring_invoices, list_due_invoices, make_due_invoices
reminders (payment reminders): send_due_reminders, send_payment_reminder, set_reminder_plan, stop_reminders, resume_reminders, list_due_reminders
purchases (suppliers, their bills, expenses and payments to suppliers): record_bill, submit_bill, cancel_bill, delete_draft_bill, list_bills, record_expense, pay_supplier, reverse_supplier_payment, add_supplier, change_supplier, list_suppliers
stock (goods received, stock counts and write-offs): record_goods_received, reverse_goods_received, record_opening_stock, record_stock_count, write_off_stock, cancel_stock_movement
bank (bank and cash accounts, statements, reconciling, transfers): add_bank_account, add_cash_account, import_statement, list_statements, reconcile_account, explain_difference, record_transfer
tax (tax rates, tax-exempt customers, payments to the tax office): add_tax_rate, change_tax_rate, list_tax_rates, record_tax_payment, record_tax_refund, reverse_tax_payment, set_customer_tax_exempt
ledger (journal entries, the chart of accounts, ledger lines, exchange rates): record_journal, add_account, list_accounts, list_transactions, recategorize_transaction, set_exchange_rate, get_exchange_rate
year_end (year end, locked periods, the export for the tax preparer): close_year, lock_periods, open_fiscal_year, run_year_end_checklist, export_books
tags (tags such as department or project on ledger lines): add_dimension_kind, add_dimension_value, freeze_dimension_value, list_dimensions, list_tagged_lines
company (company set-up: profile, people, opening balances): set_up_company, set_company_profile, add_person, record_opening_position"""

#: The offerable first-party actions that the table does not name, placed on
#: purpose in their plugin's area. A new tool fails this test until it is
#: placed in the table or added here.
OUTSIDE_THE_TABLE = {"update_email_sender": "email",
                     "mfg_bom_save": "manufacturing"}


def _placed() -> list[str]:
    return [tool for _key, _purpose, tools in areas.AREAS for tool in tools]


def test_table_has_the_designs_areas_and_tools():
    load_plugins()
    assert [key for key, _purpose, _tools in areas.AREAS] == [
        "invoices", "customers_items", "quotes_orders", "recurring", "reminders", "purchases",
        "stock", "bank", "tax", "ledger", "year_end", "tags", "company"]
    placed = _placed()
    assert len(placed) == 100 and len(set(placed)) == 100
    assert areas.CORE == ("get_report", "get_metric", "switch_on_plugin", "list_plugins")
    assert not set(placed) & set(areas.CORE)
    unknown = [name for name in [*placed, *areas.CORE] if name not in REGISTRY.contracts]
    assert unknown == [], unknown


def test_each_offerable_contract_has_an_area_or_is_core():
    """Each contract the door can offer has an area or is in the
    core; a contract with no place in the table gets its plugin's area."""
    load_plugins()
    placed = set(_placed())
    outside = {}
    for name in REGISTRY.contracts:
        if name in NOT_OFFERED:
            continue
        if name in areas.CORE:
            assert areas.area_of(name) is None, name
            continue
        area = areas.area_of(name)
        assert area is not None, name
        if name not in placed:
            outside[name] = area
            assert area == REGISTRY.contract_plugin[name], name
    assert outside == OUTSIDE_THE_TABLE
    assert areas.area_of("run_payroll") is None
    assert areas.area_of(None) is None


def test_a_plugin_area_uses_the_plugins_title_and_adds():
    load_plugins()
    plugin = REGISTRY.plugins["email"]
    assert areas.purpose_of("email") == f"{plugin.title}. {plugin.adds.rstrip('.')}"
    assert areas.index_line("email", ["update_email_sender"]) == (
        f"email ({plugin.title}. {plugin.adds.rstrip('.')}): update_email_sender")
    assert "email" in areas.known_areas()
    assert set(areas.known_areas()) >= {key for key, _purpose, _tools in areas.AREAS}
    assert "email" in areas.group(["update_email_sender"])


def test_index_words_are_the_designs():
    """All 100 tools offered and none loaded: the description holds the index words."""
    load_plugins()
    grouped = areas.group(reversed(_placed()))
    lines = [areas.index_line(area, tools) for area, tools in grouped.items()]
    assert areas.loader_description(lines) == DESIGN_INDEX
    assert len(areas.INTRO.split(". ")) == 8


def test_group_follows_the_table_and_skips_the_core():
    load_plugins()
    grouped = areas.group(["list_invoices", "get_metric", "create_invoice", "add_item"])
    assert grouped == {"invoices": ["create_invoice", "list_invoices"],
                       "customers_items": ["add_item"]}


def test_load_tools_input_is_one_text_field_with_a_fixed_list():
    """One text field with a fixed list of values and nothing more."""
    tool = loader_tool_def(["invoices (x): create_invoice", "bank (y): add_bank_account"],
                           ["invoices", "bank"])
    assert tool.name == LOADER_TOOL == "load_tools"
    assert tool.title == "Load tools"
    assert tool.input_schema == {
        "type": "object",
        "properties": {"area": {"type": "string", "enum": ["invoices", "bank"],
                                "description": "The name of one area from the list."}},
        "required": ["area"]}
    marks = tool.annotations
    assert (marks.read_only_hint, marks.destructive_hint, marks.idempotent_hint,
            marks.open_world_hint) == (True, False, True, False)
    assert tool.output_schema is None
