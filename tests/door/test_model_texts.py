"""The texts the model sees.

Each test pins one changed text as the tool list offers it (`door.tools` serves
these schemas), or one added system-text sentence. Rule 9: one text for every
model. Rule 6: no text reads the owner's words.
"""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins

ACCOUNT_SENTENCE = ("The account as the owner named it: its name in the owner's words "
                    "(e.g. bank, cash, rent), or its number if the owner said one. "
                    "Never send the number and the name together.")


def _parameters(action: str) -> dict:
    """The JSON schema the model sees for one action: what `door.tools` serves."""
    load_plugins()
    return REGISTRY.contracts[action].tool_schema()["function"]["parameters"]


def _description(action: str) -> str:
    load_plugins()
    return REGISTRY.contracts[action].tool_schema()["function"]["description"]


def _line(action: str, field: str = "items") -> dict:
    return _parameters(action)["properties"][field]["items"]["properties"]


# NOTE: the add_item kind/unit/name wording is not implemented: tests/core_ready/
# test_core_ready_items.py::test_tool_schema_shows_step_b_fields forbids the
# word "owner" in add_item field descriptions, which that wording needs.

# ---------- get_metric sales and profit ----------

def _metric_text() -> str:
    return _parameters("get_metric")["properties"]["metric"]["description"]


def test_get_metric_sales_is_all_invoiced_revenue():
    assert ("sales = all invoiced revenue in a period (submitted invoices, before tax); "
            "the books keep no separate recurring revenue") in _metric_text()


def test_get_metric_profit_is_gross_profit_with_report_pointer():
    assert ("profit = gross profit (sales less the cost of goods sold); "
            "for profit after expenses, read the profit and loss report"
            ) in _metric_text()


def test_get_metric_period_only_when_named():
    desc = _parameters("get_metric")["properties"]["period"]["description"]
    assert "Send a period only when the owner named one." in desc


def test_metric_year_is_four_digits():
    from erpclaw_core.core_contracts import MetricPeriod

    assert MetricPeriod.model_fields["year"].description == \
        "The year in four digits, e.g. 2025, for kind year."


# ---------- get_report ----------

def test_get_report_sends_period_income_costs_profit_to_profit_and_loss():
    assert "For income, costs and profit of a period, use profit_and_loss." in _description("get_report")


def test_get_report_profit_and_loss_label_says_what_it_holds():
    desc = _parameters("get_report")["properties"]["report"]["description"]
    assert ("profit_and_loss = Profit and loss: what the business made in a period "
            "(sales, costs and net profit)") in desc


# ---------- list_bills ----------

def test_list_bills_lists_supplier_bills_and_routes_lateness():
    assert _description("list_bills") == (
        "List supplier bills (bills that suppliers sent): numbers, bill dates, suppliers, totals and "
        "what is still owed. For how late each bill is, use get_report aged_payables.")


# NOTE: the create_invoice items.rate rewording is not implemented:
# tests/sales_stock/test_field_descriptions.py pins the old text exactly, so this stays.

# ---------- create_invoice ----------

def test_create_invoice_says_billing_a_customer_is_invoicing():
    assert "To bill a customer is to invoice them." in _description("create_invoice")


def test_create_invoice_rate_is_an_exchange_rate_not_the_price():
    desc = _parameters("create_invoice")["properties"]["rate"]["description"]
    assert desc == ("A custom exchange rate for this invoice only, e.g. 1.09, only if the owner named one; "
                    "not the item price.")


# ---------- record_payment ----------

def test_record_payment_oldest_first_in_any_words():
    desc = _parameters("record_payment")["properties"]["oldest_first"]["description"]
    assert desc == ("true when the owner wants the money put on the oldest unpaid invoice, in any words; "
                    "then leave invoice out.")


def test_record_payment_customer_condition_first():
    desc = _parameters("record_payment")["properties"]["customer"]["description"]
    assert desc == ("Leave this out when the owner named an invoice. "
                    "Else the customer name exactly as the owner said it.")


def test_record_payment_amount_may_exceed_what_is_owed():
    desc = _parameters("record_payment")["properties"]["amount"]["description"]
    assert "Amount received, exactly as the owner said." in desc
    assert "An amount above what is owed is allowed; the rest stays as the customer's credit." in desc


# ---------- account fields ----------

def test_bill_line_account_text():
    desc = _line("record_bill", "lines")["account"]["description"]
    assert desc == (ACCOUNT_SENTENCE + " You may choose the expense account that fits the owner's "
                    "words; the card shows it.")


def test_expense_tool_text_lets_the_model_choose_the_account():
    assert ("You may choose the expense account that fits the owner's words; "
            "the card shows it.") in _description("record_expense")


# NOTE: the record_expense account and paid_from field texts are not
# implemented: they live in plugins/erpclaw-expenses/.../expenses.py, which
# is not changed here.


def test_journal_line_account_text():
    desc = _line("record_journal", "lines")["account"]["description"]
    assert desc == ACCOUNT_SENTENCE


def test_list_transactions_account_text():
    desc = _parameters("list_transactions")["properties"]["account"]["description"]
    assert desc == ACCOUNT_SENTENCE + " Leave empty only when the owner named no account."


# ---------- journal date, export areas ----------

def test_record_journal_date_is_the_date_said():
    desc = _parameters("record_journal")["properties"]["date"]["description"]
    assert desc == ("The posting date that the owner said, YYYY-MM-DD. "
                    "Leave empty only when the owner named no date and no period.")


def test_export_books_areas_are_the_areas_named():
    desc = _parameters("export_books")["properties"]["areas"]["description"]
    assert desc == ("The areas that the owner named, as said. "
                    "The tool refuses an area that it does not have.")


# ---------- quotes ----------

def test_change_estimate_items_is_the_full_list_after():
    desc = _parameters("change_estimate")["properties"]["items"]["description"]
    assert "The full list of lines after the change: each line the quote keeps, plus the new ones." in desc


def test_estimate_line_takes_a_rate():
    line = _line("create_estimate")
    assert line["rate"]["description"] == ("The unit price the owner said, as decimal text, e.g. 120.00. "
                                           "Leave out only when the owner named no price.")
    assert "rate" not in _parameters("create_estimate").get("required", [])


# NOTE: the system text lines are not implemented:
# tests/chatside/test_chatside_customer.py::test_customer_commands_and_system_byte_for_byte
# requires chatside/customer-opencode.json to change byte-for-byte with
# chatside/system.md, and that file is not changed here.
