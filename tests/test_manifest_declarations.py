"""Every first-party manifest declares what the fixed lists say today: the contract version and tier of each
manifest, the tool areas with their words and tools in order, the number series with their owners, the
posting types with their state and words, and the rights. Today's lists are written here as literals."""
from __future__ import annotations

from pathlib import Path

import pytest

from erpclaw_core import plugins
from erpclaw_core.manifest import Manifest
from erpclaw_core.plugins import REGISTRY

ENGINE = Path(__file__).resolve().parents[1]

DEFAULT = ("sales", "sales_quotes", "sales_documents", "purchases", "expenses", "chart", "journal", "transfer",
           "transactions", "year_end", "export", "bank", "tax", "currency", "reports", "stock", "move_in")
OPTIONAL = ("approvals", "bank_feeds", "email", "email_folder", "exchange_rates", "maintenance", "manufacturing",
            "payments", "quality", "usa", "warehouse", "projects", "pos", "ledger_link", "payroll_import",
            "shop_link", "crm", "fixed_assets", "budgets")

# key, words, place, owner
AREAS = [
    ("invoices", "invoices, credit notes, customer payments and refunds, files on a document", 10, "sales"),
    ("customers_items", "customers and the items you sell", 20, "core"),
    ("quotes_orders", "quotes (estimates) and sales orders", 30, "sales_quotes"),
    ("recurring", "invoices that repeat on a schedule", 40, "sales"),
    ("reminders", "payment reminders", 50, "sales"),
    ("purchases", "suppliers, their bills, expenses and payments to suppliers", 60, "purchases"),
    ("purchase_orders", "Purchase orders, receipts, returns and what suppliers still owe.", 65, "purchases"),
    ("reorder", "What is short, and what to buy: for the open customer orders, for the parts of products to make, "
     "and for the reorder levels. Use this for any question about what is short.", 67,
     "purchases"),
    ("stock", "goods received, stock counts and write-offs", 70, "stock"),
    ("stock_counts", "stock counts: count plans, count sheets, stock value against the ledger", 72, "stock"),
    ("stock_setup", "warehouses, barcodes, item categories and the catalog; "
     "stock by item, warehouse, lot and serial", 74, "stock"),
    ("warehouse", "pick lists and packages in a warehouse", 76, "warehouse"),
    ("manufacturing", "recipes (bills of materials), kit builds, work orders and work centers", 78, "manufacturing"),
    ("bank", "bank and cash accounts, statements, reconciling, transfers", 80, "bank"),
    ("payments", "online payments: pay links on invoices, the payments, refunds, disputes and payouts of Stripe, "
     "and the payments of PayPal", 84, "payments"),
    ("bank_feeds", "bank lines from your bank through SimpleFIN, without a file", 86, "bank_feeds"),
    ("tax", "tax rates, tax-exempt customers, payments to the tax office", 90, "tax"),
    ("ledger", "journal entries, the chart of accounts, ledger lines, exchange rates", 100, "journal"),
    ("year_end", "year end, locked periods, the export for the tax preparer", 110, "year_end"),
    ("tags", "tags such as department or project on ledger lines", 120, "core"),
    ("company", "company set-up: profile, people, opening balances", 130, "core"),
    ("move_in", "moving in from another system: customers, suppliers, items, open invoices and bills, "
     "opening stock and opening balances from CSV files", 140, "move_in"),
    ("approvals", "approval rules: who approves a money card from which amount", 150, "approvals"),
    ("quality", "quality inspections", 160, "quality"),
    ("maintenance", "equipment, service requests, preventive schedules and service visits", 170, "maintenance"),
    ("crm", "leads, contacts, opportunities and activities", 180, "crm"),
    ("projects", "projects, tasks, time, billing of time and job cost", 190, "projects"),
    ("ledger_link", "the account map and journal files for QuickBooks Online", 200, "ledger_link"),
    ("fixed_assets", "asset categories, the asset register, depreciation, and selling or scrapping assets", 210,
     "fixed_assets"),
    ("payroll_import", "a payroll provider's pay runs and their account map", 220, "payroll_import"),
    ("pos", "counter sales, tills and cash sessions", 230, "pos"),
    ("shop_link", "orders and refunds from your online shop", 240, "shop_link"),
    ("budgets", "expense budgets and actual spending", 250, "budgets"),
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
    ("list_messages", "invoices", 500, "core"),
    ("reverse_credit_note", "invoices", 510, "sales"),
    ("reverse_discount", "invoices", 520, "sales"),
    ("reverse_write_off", "invoices", 530, "sales"),
    ("reverse_refund", "invoices", 540, "sales"),
    ("add_customer", "customers_items", 10, "core"),
    ("change_customer", "customers_items", 20, "core"),
    ("list_customers", "customers_items", 30, "core"),
    ("set_billing_address", "customers_items", 40, "sales"),
    ("set_ship_to_address", "customers_items", 45, "sales"),
    ("set_customer_price_list", "customers_items", 50, "sales"),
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
    ("request_deposit", "quotes_orders", 65, "sales"),
    ("get_estimate_document", "quotes_orders", 70, "sales_documents"),
    ("create_sales_order", "quotes_orders", 80, "sales"),
    ("deliver_order", "quotes_orders", 90, "sales"),
    ("list_sales_orders", "quotes_orders", 100, "sales"),
    ("change_sales_order", "quotes_orders", 110, "sales"),
    ("cancel_sales_order", "quotes_orders", 120, "sales"),
    ("get_sales_order_document", "quotes_orders", 130, "sales_documents"),
    ("set_item_price", "quotes_orders", 140, "sales"),
    ("get_delivery_note_document", "quotes_orders", 140, "sales_documents"),
    ("list_item_prices", "quotes_orders", 150, "sales"),
    ("record_sales_return", "quotes_orders", 1000, "sales"),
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
    ("hold_bill", "purchases", 140, "purchases"),
    ("release_bill", "purchases", 150, "purchases"),
    ("set_match_tolerances", "purchases", 500, "purchases"),
    ("cover_bill_with_order", "purchases", 510, "purchases"),
    ("reverse_expense", "purchases", 520, "expenses"),
    ("record_supplier_credit", "purchases", 600, "purchases"),
    ("create_purchase_order", "purchase_orders", 10, "purchases"),
    ("get_purchase_order", "purchase_orders", 20, "purchases"),
    ("list_purchase_orders", "purchase_orders", 30, "purchases"),
    ("list_open_purchase_lines", "purchase_orders", 40, "purchases"),
    ("list_unconfirmed_orders", "purchase_orders", 50, "purchases"),
    ("record_order_confirmation", "purchase_orders", 60, "purchases"),
    ("change_purchase_order", "purchase_orders", 70, "purchases"),
    ("cancel_purchase_order", "purchase_orders", 80, "purchases"),
    ("close_purchase_orders", "purchase_orders", 90, "purchases"),
    ("get_purchase_order_document", "purchase_orders", 100, "purchases"),
    ("email_purchase_order", "purchase_orders", 110, "purchases"),
    ("receive_purchase_order", "purchase_orders", 120, "purchases"),
    ("cancel_purchase_receipt", "purchase_orders", 130, "purchases"),
    ("get_goods_receipt", "purchase_orders", 140, "purchases"),
    ("list_goods_receipts", "purchase_orders", 150, "purchases"),
    ("return_to_supplier", "purchase_orders", 160, "purchases"),
    ("list_supplier_returns", "purchase_orders", 170, "purchases"),
    ("get_discrepancy_report", "purchase_orders", 500, "purchases"),
    ("set_reorder_level", "reorder", 10, "purchases"),
    ("list_reorder_proposals", "reorder", 20, "purchases"),
    ("order_from_proposals", "reorder", 30, "purchases"),
    ("record_goods_received", "stock", 10, "stock"),
    ("reverse_goods_received", "stock", 20, "stock"),
    ("record_opening_stock", "stock", 30, "stock"),
    ("record_stock_count", "stock", 40, "stock"),
    ("write_off_stock", "stock", 50, "stock"),
    ("cancel_stock_movement", "stock", 60, "stock"),
    ("move_stock", "stock", 70, "stock"),
    ("request_stock", "stock", 80, "stock"),
    ("get_stock_request", "stock", 90, "stock"),
    ("set_item_category", "stock", 100, "stock"),
    ("list_catalog", "stock", 110, "stock"),
    ("reserve_stock", "stock", 120, "stock"),
    ("release_reservation", "stock", 130, "stock"),
    ("set_default_bin", "stock", 140, "stock"),
    ("add_landed_cost", "stock", 1200, "stock"),
    ("list_landed_costs", "stock", 1210, "stock"),
    ("reverse_landed_cost", "stock", 1220, "stock"),
    ("plan_stock_count", "stock_counts", 20, "stock"),
    ("record_count_sheet", "stock_counts", 30, "stock"),
    ("stock_vs_books", "stock_counts", 40, "stock"),
    ("add_warehouse", "stock_setup", 10, "stock"),
    ("change_warehouse", "stock_setup", 20, "stock"),
    ("list_warehouses", "stock_setup", 30, "stock"),
    ("list_stock", "stock_setup", 40, "stock"),
    ("trace_lot", "stock_setup", 50, "stock"),
    ("get_serial", "stock_setup", 60, "stock"),
    ("add_barcode", "stock_setup", 70, "stock"),
    ("remove_barcode", "stock_setup", 80, "stock"),
    ("add_bin", "warehouse", 10, "warehouse"),
    ("rename_bin", "warehouse", 20, "warehouse"),
    ("move_between_bins", "warehouse", 30, "warehouse"),
    ("get_bin_stock", "warehouse", 40, "warehouse"),
    ("make_pick_list", "warehouse", 50, "warehouse"),
    ("confirm_pick", "warehouse", 60, "warehouse"),
    ("cancel_pick_list", "warehouse", 70, "warehouse"),
    ("get_pick_list", "warehouse", 80, "warehouse"),
    ("pack_pick", "warehouse", 90, "warehouse"),
    ("get_packing_slip", "warehouse", 100, "warehouse"),
    ("get_labels", "warehouse", 110, "warehouse"),
    ("mfg_bom_save", "manufacturing", 10, "manufacturing"),
    ("list_boms", "manufacturing", 20, "manufacturing"),
    ("get_bom", "manufacturing", 30, "manufacturing"),
    ("build_kit", "manufacturing", 40, "manufacturing"),
    ("unbuild_kit", "manufacturing", 50, "manufacturing"),
    ("create_work_order", "manufacturing", 60, "manufacturing"),
    ("release_work_order", "manufacturing", 70, "manufacturing"),
    ("complete_work_order", "manufacturing", 80, "manufacturing"),
    ("close_work_order", "manufacturing", 90, "manufacturing"),
    ("cancel_work_order", "manufacturing", 100, "manufacturing"),
    ("add_work_center", "manufacturing", 110, "manufacturing"),
    ("change_work_center", "manufacturing", 120, "manufacturing"),
    ("archive_work_center", "manufacturing", 130, "manufacturing"),
    ("list_work_centers", "manufacturing", 140, "manufacturing"),
    ("add_operation", "manufacturing", 150, "manufacturing"),
    ("list_operations", "manufacturing", 160, "manufacturing"),
    ("list_planned_work_orders", "manufacturing", 170, "manufacturing"),
    ("create_planned_work_orders", "manufacturing", 180, "manufacturing"),
    ("set_planning_settings", "manufacturing", 190, "manufacturing"),
    ("record_time_log", "manufacturing", 200, "manufacturing"),
    ("list_time_logs", "manufacturing", 210, "manufacturing"),
    ("add_bank_account", "bank", 10, "bank"),
    ("add_cash_account", "bank", 20, "core"),
    ("import_statement", "bank", 30, "bank"),
    ("list_statements", "bank", 40, "bank"),
    ("reconcile_account", "bank", 50, "bank"),
    ("clear_bank_item", "bank", 55, "bank"),
    ("reopen_statement", "bank", 56, "bank"),
    ("explain_difference", "bank", 60, "bank"),
    ("record_transfer", "bank", 70, "transfer"),
    ("post_line_entry", "bank", 80, "bank"),
    ("add_bank_rule", "bank", 90, "bank"),
    ("change_bank_rule", "bank", 100, "bank"),
    ("list_bank_rules", "bank", 110, "bank"),
    ("remove_statement", "bank", 500, "bank"),
    ("reverse_transfer", "bank", 500, "transfer"),
    ("set_up_payments", "payments", 10, "payments"),
    ("make_pay_link", "payments", 20, "payments"),
    ("close_pay_link", "payments", 25, "payments"),
    ("check_payments", "payments", 30, "payments"),
    ("post_provider_results", "payments", 40, "payments"),
    ("record_hand_paid_refund", "payments", 45, "payments"),
    ("list_provider_results", "payments", 50, "payments"),
    ("list_pay_links", "payments", 60, "payments"),
    ("test_payment_keys", "payments", 70, "payments"),
    ("close_provider_result", "payments", 500, "payments"),
    ("bind_feed_account", "bank_feeds", 20, "bank_feeds"),
    ("import_feed_lines", "bank_feeds", 30, "bank_feeds"),
    ("fetch_bank_lines", "bank_feeds", 700, "bank_feeds"),
    ("list_feed_lines", "bank_feeds", 710, "bank_feeds"),
    ("test_bank_feed_key", "bank_feeds", 720, "bank_feeds"),
    ("add_tax_rate", "tax", 10, "tax"),
    ("change_tax_rate", "tax", 20, "tax"),
    ("list_tax_rates", "tax", 30, "tax"),
    ("record_tax_payment", "tax", 40, "tax"),
    ("record_tax_refund", "tax", 50, "tax"),
    ("reverse_tax_payment", "tax", 60, "tax"),
    ("set_customer_tax_exempt", "tax", 70, "tax"),
    ("set_item_tax", "tax", 80, "tax"),
    ("record_journal", "ledger", 10, "journal"),
    ("add_account", "ledger", 20, "chart"),
    ("import_chart", "ledger", 21, "move_in"),
    ("change_account", "ledger", 25, "chart"),
    ("list_accounts", "ledger", 30, "chart"),
    ("merge_accounts", "ledger", 35, "chart"),
    ("list_account_history", "ledger", 37, "chart"),
    ("list_transactions", "ledger", 40, "transactions"),
    ("recategorize_transaction", "ledger", 50, "transactions"),
    ("set_exchange_rate", "ledger", 60, "currency"),
    ("get_exchange_rate", "ledger", 70, "exchange_rates"),
    ("revalue_open_balances", "ledger", 80, "currency"),
    ("reverse_journal", "ledger", 500, "journal"),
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
    ("set_earlier_books", "company", 45, "core"),
    ("list_persons", "company", 50, "core"),
    ("list_audit", "company", 60, "core"),
    ("change_person", "company", 70, "core"),
    ("remove_person", "company", 80, "core"),
    ("add_app", "company", 90, "core"),
    ("get_company_profile", "company", 500, "core"),
    ("consent_feedback", "company", 510, "core"),
    ("give_feedback", "company", 520, "core"),
    ("get_feedback_file", "company", 530, "core"),
    ("withdraw_feedback_consent", "company", 540, "core"),
    ("set_policy_limit", "company", 550, "core"),
    ("list_policy_limits", "company", 560, "core"),
    ("withdraw_hosted_consent", "company", 570, "core"),
    ("movein_files", "move_in", 5, "move_in"),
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
    ("import_movein_open_order", "move_in", 1500, "move_in"),
    ("import_movein_open_purchase_order", "move_in", 1510, "move_in"),
    ("set_approval_rule", "approvals", 500, "approvals"),
    ("remove_approval_rule", "approvals", 510, "approvals"),
    ("list_approval_rules", "approvals", 520, "approvals"),
    ("add_equipment", "maintenance", 10, "maintenance"),
    ("list_equipment", "maintenance", 20, "maintenance"),
    ("change_equipment", "maintenance", 30, "maintenance"),
    ("record_maintenance_request", "maintenance", 40, "maintenance"),
    ("list_maintenance_requests", "maintenance", 50, "maintenance"),
    ("close_maintenance_request", "maintenance", 60, "maintenance"),
    ("add_preventive_schedule", "maintenance", 70, "maintenance"),
    ("list_preventive_schedules", "maintenance", 80, "maintenance"),
    ("change_preventive_schedule", "maintenance", 90, "maintenance"),
    ("record_service_visit", "maintenance", 100, "maintenance"),
    ("list_service_visits", "maintenance", 110, "maintenance"),
    ("get_service_visit", "maintenance", 120, "maintenance"),
    ("bill_service_visit", "maintenance", 130, "maintenance"),
    ("issue_service_visit_parts", "maintenance", 140, "maintenance"),
    ("cancel_service_visit", "maintenance", 150, "maintenance"),
    ("save_inspection_template", "quality", 10, "quality"),
    ("list_inspection_templates", "quality", 20, "quality"),
    ("record_inspection", "quality", 30, "quality"),
    ("record_verdict", "quality", 40, "quality"),
    ("attach_certificate", "quality", 50, "quality"),
    ("list_certificates", "quality", 60, "quality"),
    ("remove_certificate", "quality", 70, "quality"),
    ("list_inspections", "quality", 80, "quality"),
    ("get_inspection", "quality", 90, "quality"),
    ("raise_non_conformance", "quality", 100, "quality"),
    ("plan_action", "quality", 110, "quality"),
    ("complete_resolution", "quality", 120, "quality"),
    ("resolve_non_conformance", "quality", 130, "quality"),
    ("cancel_non_conformance", "quality", 140, "quality"),
    ("list_non_conformances", "quality", 150, "quality"),
    ("get_non_conformance", "quality", 160, "quality"),
    ("list_actions", "quality", 170, "quality"),
    ("get_action", "quality", 180, "quality"),
    ("add_lead", "crm", 10, "crm"),
    ("list_leads", "crm", 20, "crm"),
    ("get_lead", "crm", 30, "crm"),
    ("close_lead", "crm", 40, "crm"),
    ("convert_lead", "crm", 50, "crm"),
    ("add_contact", "crm", 60, "crm"),
    ("list_contacts", "crm", 70, "crm"),
    ("get_contact", "crm", 80, "crm"),
    ("add_opportunity", "crm", 90, "crm"),
    ("list_opportunities", "crm", 100, "crm"),
    ("get_opportunity", "crm", 110, "crm"),
    ("change_opportunity_stage", "crm", 120, "crm"),
    ("record_activity", "crm", 130, "crm"),
    ("list_activities", "crm", 140, "crm"),
    ("complete_activity", "crm", 150, "crm"),
    ("make_estimate_for_opportunity", "crm", 160, "crm"),
    ("add_project", "projects", 10, "projects"),
    ("change_project", "projects", 20, "projects"),
    ("list_projects", "projects", 30, "projects"),
    ("get_project", "projects", 40, "projects"),
    ("close_project", "projects", 50, "projects"),
    ("add_task", "projects", 60, "projects"),
    ("record_time", "projects", 70, "projects"),
    ("list_time", "projects", 80, "projects"),
    ("cancel_time", "projects", 90, "projects"),
    ("bill_project_time", "projects", 100, "projects"),
    ("list_project_billings", "projects", 110, "projects"),
    ("map_ledger_accounts", "ledger_link", 10, "ledger_link"),
    ("list_ledger_account_map", "ledger_link", 20, "ledger_link"),
    ("make_ledger_batch", "ledger_link", 30, "ledger_link"),
    ("confirm_ledger_batch", "ledger_link", 40, "ledger_link"),
    ("export_ledger_batch_again", "ledger_link", 50, "ledger_link"),
    ("list_ledger_batches", "ledger_link", 60, "ledger_link"),
    ("get_ledger_batch", "ledger_link", 70, "ledger_link"),
    ("add_asset_category", "fixed_assets", 10, "fixed_assets"),
    ("change_asset_category", "fixed_assets", 20, "fixed_assets"),
    ("list_asset_categories", "fixed_assets", 30, "fixed_assets"),
    ("add_asset", "fixed_assets", 40, "fixed_assets"),
    ("change_asset", "fixed_assets", 50, "fixed_assets"),
    ("list_assets", "fixed_assets", 60, "fixed_assets"),
    ("get_asset", "fixed_assets", 70, "fixed_assets"),
    ("remove_asset", "fixed_assets", 80, "fixed_assets"),
    ("make_depreciation_schedule", "fixed_assets", 90, "fixed_assets"),
    ("post_depreciation", "fixed_assets", 100, "fixed_assets"),
    ("reverse_depreciation", "fixed_assets", 110, "fixed_assets"),
    ("list_depreciation", "fixed_assets", 120, "fixed_assets"),
    ("dispose_asset", "fixed_assets", 130, "fixed_assets"),
    ("reverse_asset_disposal", "fixed_assets", 140, "fixed_assets"),
    ("set_payroll_map", "payroll_import", 10, "payroll_import"),
    ("list_payroll_map", "payroll_import", 20, "payroll_import"),
    ("import_pay_run", "payroll_import", 30, "payroll_import"),
    ("list_pay_runs", "payroll_import", 40, "payroll_import"),
    ("get_pay_run", "payroll_import", 50, "payroll_import"),
    ("reverse_pay_run", "payroll_import", 60, "payroll_import"),
    ("link_pay_run_payment", "payroll_import", 70, "payroll_import"),
    ("unlink_pay_run_payment", "payroll_import", 80, "payroll_import"),
    ("set_up_till", "pos", 10, "pos"),
    ("change_till", "pos", 20, "pos"),
    ("list_tills", "pos", 30, "pos"),
    ("open_till_session", "pos", 40, "pos"),
    ("record_counter_sale", "pos", 50, "pos"),
    ("list_counter_sales", "pos", 60, "pos"),
    ("get_counter_sale", "pos", 70, "pos"),
    ("get_counter_receipt", "pos", 80, "pos"),
    ("close_till_session", "pos", 90, "pos"),
    ("list_till_sessions", "pos", 100, "pos"),
    ("return_counter_sale", "pos", 110, "pos"),
    ("set_up_shop", "shop_link", 10, "shop_link"),
    ("fetch_shop_orders", "shop_link", 20, "shop_link"),
    ("list_shop_orders", "shop_link", 30, "shop_link"),
    ("post_shop_orders", "shop_link", 40, "shop_link"),
    ("post_shop_refunds", "shop_link", 50, "shop_link"),
    ("close_shop_row", "shop_link", 70, "shop_link"),
    ("set_budget", "budgets", 10, "budgets"),
    ("change_budget", "budgets", 20, "budgets"),
    ("archive_budget", "budgets", 30, "budgets"),
    ("list_budgets", "budgets", 40, "budgets"),
    ("budget_against_actual", "budgets", 50, "budgets"),
    ("list_budget_warnings", "budgets", 60, "budgets"),
]

# series, owner
SERIES = {"JE": "core", "OP": "core", "SPAY": "core", "INV": "sales", "CN": "sales", "PAY": "sales",
          "REF": "sales", "REC": "sales", "SO": "sales", "DN": "sales", "SR": "sales", "SC": "stock", "GR": "stock",
          "OS": "stock", "SW": "stock", "REQ": "stock", "RSV": "stock", "LC": "stock", "LOT": "stock",
          "CP": "stock", "MV": "stock",
          "TPAY": "tax", "TREF": "tax", "EXP": "expenses", "BILL": "purchases", "PO": "purchases",
          "PRN": "purchases", "RTN": "purchases", "PCN": "purchases", "EST": "sales_quotes", "TR": "transfer",
          "PK": "warehouse", "PKG": "warehouse", "KB": "manufacturing", "WO": "manufacturing", "QI": "quality",
          "NC": "quality", "QA": "quality",
          "RV": "currency", "EQ": "maintenance", "MRQ": "maintenance", "MPS": "maintenance", "MSV": "maintenance",
          "PRJ": "projects", "TE": "projects", "PB": "projects", "PS": "pos", "CS": "pos", "LB": "ledger_link",
          "PR": "payroll_import", "LD": "crm", "CTC": "crm", "OPP": "crm", "ACT": "crm", "FA": "fixed_assets",
          "BUD": "budgets"}

# type, owner, moves, label, undo, undo_action, source, direct_lines_move
POSTING_TYPES = [
    ("maint_visit_issue", "maintenance", "protected", "a service visit parts issue", "cancel the service visit",
     "cancel_service_visit", None, False),
    ("pos_rounding", "pos", "protected", "a counter sale's cash rounding", "return the sale", "return_counter_sale", None, False),
    ("pos_session_close", "pos", "protected", "a till session's counted difference",
     "correct it with a journal entry", None, None, False),
    ("asset_depreciation", "fixed_assets", "protected", "a depreciation line", "reverse the depreciation line",
     "reverse_depreciation", None, False),
    ("asset_disposal", "fixed_assets", "protected", "an asset disposal", "reverse the disposal",
     "reverse_asset_disposal", None, False),
    ("supplier_payment", "core", "protected", "a supplier payment", "reverse the payment",
     "reverse_supplier_payment", "that payment", False),
    ("sales_invoice", "sales", "protected", "an invoice", "cancel the invoice", "cancel_invoice",
     "that invoice", True),
    ("sales_payment", "sales", "protected", "a payment", "reverse the payment", "reverse_payment",
     "that payment", True),
    ("sales_return", "sales", "protected", "a sales return", "deliver the goods again against the order",
     None, None, False),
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
    ("stock_move", "stock", "protected", "a stock move", "cancel the stock movement",
     "cancel_stock_movement", "that stock move", False),
    ("stock_landed_cost", "stock", "protected", "a landed cost", "reverse the landed cost",
     "reverse_landed_cost", None, False),
    ("stock_landed_cost_moved", "stock", "protected", "part of the undo of a landed cost, which is already undone",
     "add the freight again with the right bill", None, None, False),
    ("supplier_credit", "purchases", "protected", "a supplier credit", "record a new bill for the amount",
     None, None, False),
    ("payroll_run", "payroll_import", "protected", "a pay run", "reverse the pay run",
     "reverse_pay_run", None, False),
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
    ("purchase_receipt", "purchases", "protected", "a purchase receipt", "cancel the purchase receipt",
     "cancel_purchase_receipt", "that receipt", False),
    ("purchase_return", "purchases", "protected", "a supplier return", "receive the goods again against the order",
     None, None, False),
    ("purchase_line_settlement", "purchases", "protected", "a closing amount of an order line",
     "It goes back by itself when its document is cancelled. One that a cancel made stays until the order line "
     "moves again", None, None, False),
    ("mfg_completion", "manufacturing", "protected", "a work order completion", "cancel the work order",
     "cancel_work_order", None, False),
    ("mfg_kit_build", "manufacturing", "protected", "a kit build", "unbuild the kit", "unbuild_kit", None, False),
    ("mfg_kit_unbuild", "manufacturing", "protected", "a kit unbuild", "build the kit again", "build_kit", None,
     False),
    ("transfer", "transfer", "movable", None, None, None, None, False),
    ("provider_fee", "payments", "protected", "a provider fee", "record a journal entry that reverses it", None,
     "that payment result", False),
    ("provider_chargeback", "payments", "protected", "a chargeback", "record a journal entry that reverses it",
     None, "that payment result", False),
    ("currency_revaluation", "currency", "protected", "an exchange revaluation",
     "no action is needed: the run reverses itself on the first day of the next period, so there is no need to "
     "move it back", None, None, False),
    ("currency_revaluation_undo", "currency", "protected", "an exchange revaluation reversal",
     "no action is needed: the run reverses itself on the first day of the next period, so there is no need to "
     "move it back", None, None, False),
]

# contract, owner, right
RIGHTS = [
    ("reverse_supplier_payment", "core", "reverse"),
    ("add_person", "core", "administer_users"),
    ("change_person", "core", "administer_users"),
    ("remove_person", "core", "administer_users"),
    ("switch_on_plugin", "core", "install_plugins"),
    ("switch_off_plugin", "core", "install_plugins"),
    ("add_app", "core", "install_plugins"),
    ("consent_hosted_model", "core", "manage_secrets"),
    ("withdraw_hosted_consent", "core", "manage_secrets"),
    ("consent_feedback", "core", "manage_secrets"),
    ("withdraw_feedback_consent", "core", "manage_secrets"),
    ("cancel_invoice", "sales", "reverse"),
    ("reverse_payment", "sales", "reverse"),
    ("write_off_invoice", "sales", "reverse"),
    ("reverse_credit_note", "sales", "reverse"),
    ("reverse_discount", "sales", "reverse"),
    ("reverse_write_off", "sales", "reverse"),
    ("reverse_refund", "sales", "reverse"),
    ("reverse_journal", "journal", "reverse"),
    ("reverse_expense", "expenses", "reverse"),
    ("reverse_transfer", "transfer", "reverse"),
    ("make_ledger_batch", "ledger_link", "export"),
    ("export_ledger_batch_again", "ledger_link", "export"),
    ("reverse_pay_run", "payroll_import", "reverse"),
    ("unlink_pay_run_payment", "payroll_import", "reverse"),
    ("cancel_stock_movement", "stock", "reverse"),
    ("reverse_goods_received", "stock", "reverse"),
    ("reverse_landed_cost", "stock", "reverse"),
    ("reverse_tax_payment", "tax", "reverse"),
    ("cancel_bill", "purchases", "reverse"),
    ("cancel_purchase_order", "purchases", "reverse"),
    ("cancel_purchase_receipt", "purchases", "reverse"),
    ("return_to_supplier", "purchases", "reverse"),
    ("record_supplier_credit", "purchases", "reverse"),
    ("cancel_sales_order", "sales", "reverse"),
    ("close_year", "year_end", "close_period"),
    ("lock_periods", "year_end", "close_period"),
    ("open_fiscal_year", "year_end", "close_period"),
    ("revalue_open_balances", "currency", "close_period"),
    ("update_email_sender", "email", "manage_secrets"),
]


# table.column that holds names of people or businesses, and the app that declares it
NAME_COLUMNS = [
    ("bank_account_detail.bank_name", "bank"),
    ("crm_contact.name", "crm"),
    ("crm_lead.company", "crm"),
    ("crm_lead.name", "crm"),
    ("email_sender.display_name", "email"),
    ("pay_map.provider", "payroll_import"),
    ("pay_run.provider", "payroll_import"),
    ("purchase_order.requester", "purchases"),
    ("quality_resolution.who", "quality"),
    ("supplier_bank.account_name", "purchases"),
]


@pytest.fixture(autouse=True)
def _loaded():
    plugins.load_plugins()


def _manifests() -> dict:
    return {n: REGISTRY.plugins[n].manifest for n in REGISTRY.order}


def test_every_first_party_manifest_names_the_current_plugin_contract():
    assert plugins.PLUGIN_CONTRACT == "plugin/6"
    for name, m in _manifests().items():
        assert m.plugin_contract == "plugin/6", name


def test_the_default_and_optional_plugins_match_their_lists_and_no_connector_is_one():
    assert not (set(DEFAULT) & set(OPTIONAL))
    manifests = _manifests()
    assert sorted(n for n, m in manifests.items() if m.tier == "default") == sorted(DEFAULT)
    assert sorted(n for n, m in manifests.items() if m.tier == "optional") == sorted((*OPTIONAL, "core"))
    for name in OPTIONAL:
        assert manifests[name].tier == "optional", name
    for name, p in REGISTRY.plugins.items():
        if p.kind == "connector":
            assert p.manifest.tier == "optional", name


def test_the_declared_areas_match_the_list_with_their_words_and_places():
    got = [(a.key, a.words, a.place, owner) for owner, m in _manifests().items() for a in m.areas]
    assert sorted(got) == sorted(AREAS)
    assert len({key for key, _, _, _ in got}) == len(got)


def test_the_declared_tool_places_match_the_list_in_order():
    from erpclaw_books_server import areas

    got = [(tool, place.area, place.place, owner)
           for owner, m in _manifests().items() for tool, place in m.tool_areas.items()]
    assert sorted(got) == sorted(TOOLS)
    assert len({tool for tool, _, _, _ in got}) == len(got)

    by_area: dict[str, list[str]] = {}
    for tool, area, _place, _owner in TOOLS:
        by_area.setdefault(area, []).append(tool)
    assert {key: list(tools) for key, _words, tools in areas.AREAS if tools} == by_area
    # Reverse the input so shared places exercise the registry tie-break.
    names = [tool for tool, _area, _place, _owner in reversed(TOOLS)]
    assert areas.group(names) == by_area


def test_the_declared_series_match_the_list_with_their_owners():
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


def test_the_declared_rights_match_the_list():
    got = [(c, owner, r) for owner, m in _manifests().items() for c, r in m.rights.items()]
    assert sorted(got) == sorted(RIGHTS)
    assert len({c for c, _, _ in got}) == len(got)


def test_the_declared_name_columns_match_the_list():
    got = [(entry, owner) for owner, m in _manifests().items() for entry in m.name_columns]
    assert sorted(got) == sorted(NAME_COLUMNS)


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
