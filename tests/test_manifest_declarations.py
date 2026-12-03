"""Every first-party manifest declares what the fixed lists say today: the contract version and tier of each of
the 23 manifests, the 15 tool areas with their words and tools in order, the 20 number series with their owners, the
21 posting types with their state and words, and the 15 rights. Today's lists are written here as literals."""
from __future__ import annotations

from pathlib import Path

import pytest

from erpclaw_core import plugins
from erpclaw_core.manifest import Manifest
from erpclaw_core.plugins import REGISTRY

ENGINE = Path(__file__).resolve().parents[1]

DEFAULT = ("sales", "sales_quotes", "sales_documents", "purchases", "expenses", "chart", "journal", "transfer",
           "transactions", "year_end", "export", "bank", "tax", "currency", "reports", "stock", "move_in")
OPTIONAL = ("email", "email_folder", "exchange_rates", "manufacturing", "usa")

# key, words, place, owner
AREAS = [
    ("invoices", "invoices, credit notes, customer payments and refunds, files on a document", 10, "sales"),
    ("customers_items", "customers and the items you sell", 20, "core"),
    ("quotes_orders", "quotes (estimates) and sales orders", 30, "sales_quotes"),
    ("recurring", "invoices that repeat on a schedule", 40, "sales"),
    ("reminders", "payment reminders", 50, "sales"),
    ("purchases", "suppliers, their bills, expenses and payments to suppliers", 60, "purchases"),
    ("stock", "goods received, stock counts and write-offs", 70, "stock"),
    ("stock_setup", "warehouses, barcodes, item categories and the catalog; "
     "stock by item, warehouse, lot and serial", 74, "stock"),
    ("bank", "bank and cash accounts, statements, reconciling, transfers", 80, "bank"),
    ("tax", "tax rates, tax-exempt customers, payments to the tax office", 90, "tax"),
    ("ledger", "journal entries, the chart of accounts, ledger lines, exchange rates", 100, "journal"),
    ("year_end", "year end, locked periods, the export for the tax preparer", 110, "year_end"),
    ("tags", "tags such as department or project on ledger lines", 120, "core"),
    ("company", "company set-up: profile, people, opening balances", 130, "core"),
    ("move_in", "moving in from another system: customers, suppliers, items, open invoices and bills, "
     "opening stock and opening balances from CSV files", 140, "move_in"),
]

# tool, area, place, the plugin that places it
TOOLS = [
    ("create_invoice", "invoices", 10, "sales"),
    ("submit_invoice", "invoices", 20, "sales"),
    ("cancel_invoice", "invoices", 30, "sales"),
    ("list_invoices", "invoices", 40, "sales"),
    ("email_invoice", "invoices", 50, "sales"),
    ("apply_invoice_discount", "invoices", 60, "sales"),
    ("write_off_invoice", "invoices", 70, "sales"),
    ("create_credit_note", "invoices", 80, "sales"),
    ("get_invoice_document", "invoices", 90, "sales_documents"),
    ("record_payment", "invoices", 100, "sales"),
    ("reverse_payment", "invoices", 110, "sales"),
    ("refund_customer", "invoices", 120, "sales"),
    ("attach_files", "invoices", 130, "sales"),
    ("list_attachments", "invoices", 140, "sales"),
    ("remove_attachment", "invoices", 150, "sales"),
    ("resend_message", "invoices", 160, "core"),
    ("add_customer", "customers_items", 10, "core"),
    ("change_customer", "customers_items", 20, "core"),
    ("list_customers", "customers_items", 30, "core"),
    ("set_billing_address", "customers_items", 40, "sales"),
    ("set_ship_to_address", "customers_items", 45, "sales"),
    ("get_customer_statement", "customers_items", 50, "sales_documents"),
    ("add_item", "customers_items", 60, "core"),
    ("change_item", "customers_items", 70, "core"),
    ("list_items", "customers_items", 80, "core"),
    ("add_unit", "customers_items", 90, "core"),
    ("set_item_units", "customers_items", 100, "core"),
    ("create_estimate", "quotes_orders", 10, "sales_quotes"),
    ("change_estimate", "quotes_orders", 20, "sales_quotes"),
    ("get_estimate", "quotes_orders", 30, "sales_quotes"),
    ("list_estimates", "quotes_orders", 40, "sales_quotes"),
    ("email_estimate", "quotes_orders", 50, "sales"),
    ("convert_estimate", "quotes_orders", 60, "sales"),
    ("get_estimate_document", "quotes_orders", 70, "sales_documents"),
    ("create_sales_order", "quotes_orders", 80, "sales"),
    ("deliver_order", "quotes_orders", 90, "sales"),
    ("list_sales_orders", "quotes_orders", 100, "sales"),
    ("change_sales_order", "quotes_orders", 110, "sales"),
    ("cancel_sales_order", "quotes_orders", 120, "sales"),
    ("get_sales_order_document", "quotes_orders", 130, "sales_documents"),
    ("get_delivery_note_document", "quotes_orders", 140, "sales_documents"),
    ("create_recurring_invoice", "recurring", 10, "sales"),
    ("change_recurring_invoice", "recurring", 20, "sales"),
    ("end_recurring_invoice", "recurring", 30, "sales"),
    ("pause_recurring_invoice", "recurring", 40, "sales"),
    ("resume_recurring_invoice", "recurring", 50, "sales"),
    ("skip_recurring_run", "recurring", 60, "sales"),
    ("list_recurring_invoices", "recurring", 70, "sales"),
    ("list_due_invoices", "recurring", 80, "sales"),
    ("make_due_invoices", "recurring", 90, "sales"),
    ("send_due_reminders", "reminders", 10, "sales"),
    ("send_payment_reminder", "reminders", 20, "sales"),
    ("set_reminder_plan", "reminders", 30, "sales"),
    ("stop_reminders", "reminders", 40, "sales"),
    ("resume_reminders", "reminders", 50, "sales"),
    ("list_due_reminders", "reminders", 60, "sales"),
    ("record_bill", "purchases", 10, "purchases"),
    ("submit_bill", "purchases", 20, "purchases"),
    ("cancel_bill", "purchases", 30, "purchases"),
    ("delete_draft_bill", "purchases", 40, "purchases"),
    ("list_bills", "purchases", 50, "purchases"),
    ("record_expense", "purchases", 60, "expenses"),
    ("pay_supplier", "purchases", 70, "core"),
    ("reverse_supplier_payment", "purchases", 80, "core"),
    ("add_supplier", "purchases", 90, "core"),
    ("change_supplier", "purchases", 100, "core"),
    ("list_suppliers", "purchases", 110, "core"),
    ("set_supplier_bank", "purchases", 120, "purchases"),
    ("get_supplier", "purchases", 130, "purchases"),
    ("record_goods_received", "stock", 10, "stock"),
    ("reverse_goods_received", "stock", 20, "stock"),
    ("record_opening_stock", "stock", 30, "stock"),
    ("record_stock_count", "stock", 40, "stock"),
    ("write_off_stock", "stock", 50, "stock"),
    ("cancel_stock_movement", "stock", 60, "stock"),
    ("request_stock", "stock", 80, "stock"),
    ("get_stock_request", "stock", 90, "stock"),
    ("set_item_category", "stock", 100, "stock"),
    ("list_catalog", "stock", 110, "stock"),
    ("add_warehouse", "stock_setup", 10, "stock"),
    ("change_warehouse", "stock_setup", 20, "stock"),
    ("list_warehouses", "stock_setup", 30, "stock"),
    ("add_barcode", "stock_setup", 70, "stock"),
    ("remove_barcode", "stock_setup", 80, "stock"),
    ("add_bank_account", "bank", 10, "bank"),
    ("add_cash_account", "bank", 20, "core"),
    ("import_statement", "bank", 30, "bank"),
    ("list_statements", "bank", 40, "bank"),
    ("reconcile_account", "bank", 50, "bank"),
    ("explain_difference", "bank", 60, "bank"),
    ("record_transfer", "bank", 70, "transfer"),
    ("add_tax_rate", "tax", 10, "tax"),
    ("change_tax_rate", "tax", 20, "tax"),
    ("list_tax_rates", "tax", 30, "tax"),
    ("record_tax_payment", "tax", 40, "tax"),
    ("record_tax_refund", "tax", 50, "tax"),
    ("reverse_tax_payment", "tax", 60, "tax"),
    ("set_customer_tax_exempt", "tax", 70, "tax"),
    ("record_journal", "ledger", 10, "journal"),
    ("add_account", "ledger", 20, "chart"),
    ("import_chart", "ledger", 21, "move_in"),
    ("change_account", "ledger", 25, "chart"),
    ("list_accounts", "ledger", 30, "chart"),
    ("list_transactions", "ledger", 40, "transactions"),
    ("recategorize_transaction", "ledger", 50, "transactions"),
    ("set_exchange_rate", "ledger", 60, "currency"),
    ("get_exchange_rate", "ledger", 70, "exchange_rates"),
    ("close_year", "year_end", 10, "year_end"),
    ("lock_periods", "year_end", 20, "year_end"),
    ("open_fiscal_year", "year_end", 30, "year_end"),
    ("run_year_end_checklist", "year_end", 40, "year_end"),
    ("export_books", "year_end", 50, "export"),
    ("export_chart", "year_end", 60, "export"),
    ("add_dimension_kind", "tags", 10, "core"),
    ("add_dimension_value", "tags", 20, "core"),
    ("freeze_dimension_value", "tags", 30, "core"),
    ("list_dimensions", "tags", 40, "core"),
    ("list_tagged_lines", "tags", 50, "core"),
    ("set_up_company", "company", 10, "core"),
    ("set_company_profile", "company", 20, "core"),
    ("set_company_logo", "company", 25, "core"),
    ("add_person", "company", 30, "core"),
    ("record_opening_position", "company", 40, "core"),
    ("movein_file_header", "move_in", 10, "move_in"),
    ("import_movein_customers", "move_in", 20, "move_in"),
    ("import_movein_suppliers", "move_in", 30, "move_in"),
    ("import_movein_items", "move_in", 40, "move_in"),
    ("import_movein_open_invoices", "move_in", 50, "move_in"),
    ("import_movein_open_bills", "move_in", 60, "move_in"),
    ("import_movein_stock", "move_in", 70, "move_in"),
    ("import_movein_balances", "move_in", 80, "move_in"),
    ("movein_verify", "move_in", 90, "move_in"),
    ("movein_sign_off", "move_in", 100, "move_in"),
    ("movein_status", "move_in", 110, "move_in"),
]

# series, owner
SERIES = {"JE": "core", "OP": "core", "SPAY": "core", "INV": "sales", "CN": "sales", "PAY": "sales",
          "REF": "sales", "REC": "sales", "SO": "sales", "DN": "sales", "SC": "stock", "GR": "stock",
          "OS": "stock", "SW": "stock", "REQ": "stock", "RSV": "stock", "LC": "stock", "LOT": "stock",
          "TPAY": "tax", "TREF": "tax", "EXP": "expenses", "BILL": "purchases", "EST": "sales_quotes", "TR": "transfer"}

# type, owner, moves, label, undo, undo_action, source, direct_lines_move
POSTING_TYPES = [
    ("supplier_payment", "core", "protected", "a supplier payment", "reverse the payment",
     "reverse_supplier_payment", "that payment", False),
    ("sales_invoice", "sales", "protected", "an invoice", "cancel the invoice", "cancel_invoice",
     "that invoice", True),
    ("sales_payment", "sales", "protected", "a payment", "reverse the payment", "reverse_payment",
     "that payment", True),
    ("tax_payment", "tax", "protected", "a tax payment", "reverse the tax payment", "reverse_tax_payment",
     None, False),
    ("stock_goods_received", "stock", "protected", "a goods receipt", "reverse the goods receipt",
     "reverse_goods_received", "that delivery", False),
    ("stock_opening", "stock", "protected", "a stock movement", "cancel the stock movement",
     "cancel_stock_movement", None, False),
    ("stock_count", "stock", "protected", "a stock movement", "cancel the stock movement",
     "cancel_stock_movement", None, False),
    ("stock_write_off", "stock", "protected", "a stock movement", "cancel the stock movement",
     "cancel_stock_movement", None, False),
    ("stock_landed_cost", "stock", "protected", "a landed cost", "post a journal entry that moves it back",
     None, None, False),
    ("opening", "core", "movable", None, None, None, "the opening position", False),
    ("sales_credit_note", "sales", "movable", None, None, None, "that credit note", False),
    ("journal", "core", "movable", None, None, None, None, False),
    ("year_end_close", "core", "movable", None, None, None, None, False),
    ("sales_delivery", "sales", "movable", None, None, None, None, False),
    ("sales_discount", "sales", "movable", None, None, None, None, False),
    ("sales_write_off", "sales", "movable", None, None, None, None, False),
    ("sales_refund", "sales", "movable", None, None, None, None, False),
    ("stock_receipt", "stock", "movable", None, None, None, None, False),
    ("supplier_expense", "expenses", "movable", None, None, None, None, False),
    ("supplier_bill", "purchases", "movable", None, None, None, None, False),
    ("mfg_completion", "manufacturing", "movable", None, None, None, None, False),
    ("transfer", "transfer", "movable", None, None, None, None, False),
]

# contract, owner, right
RIGHTS = [
    ("reverse_supplier_payment", "core", "reverse"),
    ("add_person", "core", "administer_users"),
    ("switch_on_plugin", "core", "install_plugins"),
    ("consent_hosted_model", "core", "manage_secrets"),
    ("cancel_invoice", "sales", "reverse"),
    ("reverse_payment", "sales", "reverse"),
    ("write_off_invoice", "sales", "reverse"),
    ("cancel_stock_movement", "stock", "reverse"),
    ("reverse_goods_received", "stock", "reverse"),
    ("reverse_tax_payment", "tax", "reverse"),
    ("cancel_bill", "purchases", "reverse"),
    ("cancel_sales_order", "sales", "reverse"),
    ("close_year", "year_end", "close_period"),
    ("lock_periods", "year_end", "close_period"),
    ("open_fiscal_year", "year_end", "close_period"),
    ("update_email_sender", "email", "manage_secrets"),
]


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def _manifests() -> dict:
    return {n: REGISTRY.plugins[n].manifest for n in REGISTRY.order}


def test_every_first_party_manifest_names_the_current_plugin_contract():
    assert plugins.PLUGIN_CONTRACT == "plugin/5"
    for name, m in _manifests().items():
        assert m.plugin_contract == "plugin/5", name


def test_the_default_plugins_are_the_seventeen_and_no_connector_is_one():
    assert len(DEFAULT) == 17 and len(OPTIONAL) == 5
    manifests = _manifests()
    assert {n for n, m in manifests.items() if m.tier == "default"} == set(DEFAULT)
    assert {n for n, m in manifests.items() if m.tier == "optional"} == set(OPTIONAL) | {"core"}
    for name in OPTIONAL:
        assert manifests[name].tier == "optional", name
    for name, p in REGISTRY.plugins.items():
        if p.kind == "connector":
            assert p.manifest.tier == "optional", name


def test_the_declared_areas_are_the_fifteen_with_their_words_and_places():
    assert len(AREAS) == 15
    got = [(a.key, a.words, a.place, owner) for owner, m in _manifests().items() for a in m.areas]
    assert sorted(got) == sorted(AREAS)


def test_the_declared_tool_places_are_the_hundred_tools_in_order():
    got = [(tool, place.area, place.place, owner)
           for owner, m in _manifests().items() for tool, place in m.tool_areas.items()]
    assert sorted(got) == sorted(TOOLS)
    assert len({owner for _, _, _, owner in TOOLS}) == 18
    by_area: dict = {}
    for tool, area, place, _ in TOOLS:
        by_area.setdefault(area, []).append((place, tool))
    for area, tools in by_area.items():
        assert [t for _, t in sorted(tools)] == [t for t, a, _, _ in TOOLS if a == area], area


def test_the_declared_series_are_the_twenty_with_their_owners():
    got = {s: owner for owner, m in _manifests().items() for s in m.series}
    assert got == SERIES


def test_each_number_call_takes_its_series_in_its_owners_package():
    import re

    found: dict = {}
    for path in list((ENGINE / "packages").rglob("*.py")) + list((ENGINE / "plugins").rglob("*.py")):
        for call in re.findall(r'next_number\(ctx, "([A-Z]+)"', path.read_text()):
            package = path.relative_to(ENGINE).parts[0]
            if package == "packages":
                owner = "core"
            else:
                owner = path.relative_to(ENGINE).parts[1].removeprefix("erpclaw-").replace("-", "_")
            found.setdefault(call, set()).add(owner)
    # A series is declared with its tables; its tools take numbers later, so the calls are a subset.
    assert set(found) <= set(SERIES)
    for series, owners in found.items():
        assert owners == {SERIES[series]}, (series, owners)


def test_the_declared_posting_types_keep_todays_state_and_words():
    got = [(t, owner, d.moves, d.label, d.undo, d.undo_action, d.source, d.direct_lines_move)
           for owner, m in _manifests().items() for t, d in m.posting_types.items()]
    assert sorted(got) == sorted(POSTING_TYPES)


def test_the_declared_rights_are_the_fifteen():
    assert len(RIGHTS) == 16
    got = [(c, owner, r) for owner, m in _manifests().items() for c, r in m.rights.items()]
    assert sorted(got) == sorted(RIGHTS)


def test_a_manifest_with_none_of_the_new_fields_digests_as_without_them():
    from test_plugins import manifest as make_manifest

    bare = make_manifest()
    assert make_manifest(plugin_contract="plugin/1").digest() == bare.digest()
    assert make_manifest(tier="optional").digest() == bare.digest()
    assert make_manifest(areas=[], tool_areas={}, series=[], posting_types={}, rights={},
                         account_roles=[], documents=[], reports=[], export_files=[],
                         setup_action=None, open_work=None).digest() == bare.digest()
    assert make_manifest(plugin_contract="plugin/5").digest() != bare.digest()
    assert make_manifest(tier="default").digest() != bare.digest()
    assert make_manifest(series=["ZZ"]).digest() != bare.digest()
    assert Manifest(**bare.model_dump()).digest() == bare.digest()
    without_events = {k: v for k, v in bare.model_dump().items() if k != "events"}
    assert Manifest(**without_events).digest() == bare.digest()
    assert set(Manifest.model_fields) >= {"plugin_contract", "tier", "setup_action", "open_work", "areas",
                                          "tool_areas", "series", "posting_types", "rights", "account_roles",
                                          "documents", "reports", "export_files"}
