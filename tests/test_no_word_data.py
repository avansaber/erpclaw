"""Dead word data stays out: the intent patterns, the catalogue exception
phrases, the refusal policy and the customer-count pattern are gone, and
every catalogue answer is unchanged."""
from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path

EXPECTED_CATALOGUE: list[tuple[str, str, str, str]] = [
    ('metric.invoice_count', 'metric', 'Invoices', ''),
    ('metric.open_invoice_count', 'metric', 'Open invoices', ''),
    ('metric.payables', 'metric', 'Owed by us', ''),
    ('metric.profit', 'metric', 'Gross profit (sales less the cost of goods sold)', ''),
    ('metric.receivables', 'metric', 'Owed to us', ''),
    ('metric.sales', 'metric', 'Sales', ''),
    ('metric.stock_on_hand', 'metric', 'Stock on hand', ''),
    ('metric.tax_owed', 'metric', 'Tax owed', ''),
    ('metric.top_customers', 'metric', 'Top customers by sales', ''),
    ('metric.unpaid_bill_count', 'metric', 'Unpaid supplier bills', ''),
    ('planned.advanced_accounting', 'area', 'advanced accounting: consolidation and revenue schedules', ''),
    ('planned.alerts', 'area', 'rule alerts', ''),
    ('planned.assets', 'area', 'fixed assets and depreciation', ''),
    ('planned.budgets', 'area', 'budgets', ''),
    ('planned.connector.csv', 'area', 'CSV export', ''),
    ('planned.connector.csv_import', 'area', 'full CSV import', ''),
    ('planned.connector.csv_journals', 'area', 'CSV journal import', ''),
    ('planned.connector.netsuite', 'area', 'NetSuite connector', ''),
    ('planned.connector.quickbooks', 'area', 'QuickBooks Online connector', ''),
    ('planned.connector.shopify', 'area', 'Shopify and webshop connector', ''),
    ('planned.connector.sso', 'area', 'single sign-on', ''),
    ('planned.connector.xero', 'area', 'Xero connector', ''),
    ('planned.country_packs', 'area', 'country packs: tax and compliance rules per country', ''),
    ('planned.customer_counts', 'area', 'customer counts', 'Customer counts are not in ERPClaw yet.'),
    ('planned.discounts', 'area', 'discounts', ''),
    ('planned.documents', 'area', 'documents and attachments', ''),
    ('planned.esign', 'area', 'electronic signatures', ''),
    ('planned.hr', 'area', 'HR: employees and leave', ''),
    ('planned.invoice_fields', 'area', 'a rate, an invoice date or a memo on an invoice', ''),
    ('planned.ledger_dimensions', 'area', 'dimensions on the ledger: cost centres, departments, projects', ''),
    ('planned.lending', 'area', 'loans and lending', ''),
    ('planned.manufacturing', 'area', 'manufacturing: bills of materials and work orders', ''),
    ('planned.messaging', 'area', 'plain-text email', ''),
    ('planned.multi_currency', 'area', 'invoices and payments in another currency', ''),
    ('planned.payment_terms', 'area', 'payment terms and due dates', ''),
    ('planned.payments_banking', 'area', 'bank accounts, reconciliation and payment runs', ''),
    ('planned.payroll', 'area', 'payroll', ''),
    ('planned.period_close', 'area', 'closing periods and the year by chat', ''),
    ('planned.purchasing', 'area', 'purchasing: purchase orders and supplier invoices', ''),
    ('planned.quality', 'area', 'quality inspections', ''),
    ('planned.schedules', 'area', 'accrual and prepaid schedules', ''),
    ('planned.several_changes', 'area', 'several changes drafted from one message', ''),
    ('planned.stock', 'area', 'stock and inventory', ''),
    ('planned.subscriptions', 'area', 'subscriptions and usage billing', ''),
    ('planned.support', 'area', 'support tickets and SLAs', ''),
    ('planned.tax_engine', 'area', 'tax calculation', ''),
    ('planned.users', 'area', 'users and permissions', 'These books have a named owner and message authors. Second-person screens and roles are not in ERPClaw yet.'),
    ('unsupported.edit_posted', 'operation', 'editing a posted document in place', "A posted document can't be edited in place: the books never change a posted entry. To correct an invoice, cancel it and issue a new one."),
]


def test_no_intent_patterns():
    from erpclaw_core import core_contracts

    assert not hasattr(core_contracts, "INTENT_PATTERNS")


def test_no_except_phrases():
    from erpclaw_core.catalogue import PLANNED, Entry

    assert "except_phrases" not in {f.name for f in fields(Entry)}
    data = json.loads(PLANNED.read_text())
    assert all("except_phrases" not in entry for entry in data["entries"])
    assert "except_phrases" not in data.get("customer_count", {})


def test_no_none_refusal_or_pattern():
    import erpclaw_core.catalogue as catalogue_module
    from erpclaw_core.catalogue import PLANNED

    data = json.loads(PLANNED.read_text())
    assert "none_refusal" not in data
    assert "pattern" not in data.get("customer_count", {})
    assert all("pattern" not in entry for entry in data["entries"])
    source = Path(catalogue_module.__file__).read_text()
    assert "none_refusal" not in source
    assert '"pattern"' not in source


def test_planned_answers_unchanged(engine):
    """The planned answers are pinned without the "op." rows, which follow the
    tool list that tests/test_manifest_declarations.py already pins."""
    from erpclaw_core.catalogue import catalogue
    from erpclaw_core.plugins import disable_plugin, is_enabled

    with engine.begin() as conn:
        for name in ("quality", "shop_link", "fixed_assets", "budgets"):  # each answers a planned row while it is on
            if is_enabled(conn, name):
                disable_plugin(conn, name)
        entries = catalogue(conn)
    actual = [
        (e.id, e.kind, e.name, e.reply)
        for e in entries
        if not e.id.startswith("op.")
    ]
    assert actual == EXPECTED_CATALOGUE
