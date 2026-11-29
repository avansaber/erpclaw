"""get_report and get_metric say what each returns; profit reads books currency.

get_report sent "cash" and bare "profit" to get_metric, which has no cash
figure and whose profit is sales less the cost of goods sold only. A cash or
bank balance lives in get_report (account_balances or balance_sheet) and net
profit in the profit_and_loss report. The profit figure says what it is in its
title and field description, and the `other` answer names the report that holds
a figure get_metric does not have.

get_metric profit summed the debit/credit columns, so a foreign sale counted
in its own currency. It sums functional_debit/functional_credit.
"""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.db import EVAL_MARK, mark_demo
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_core.setup import create_own_books

from conftest import drop_everything, empty_books

TODAY = "2026-11-15"
INVOICE_DAY = "2026-11-05"


def _report_description() -> str:
    load_plugins()
    return REGISTRY.contracts["get_report"].tool_schema()["function"]["description"]


def _metric_description() -> str:
    load_plugins()
    schema = REGISTRY.contracts["get_metric"].tool_schema()["function"]
    return schema["parameters"]["properties"]["metric"]["description"]


def test_get_report_keeps_single_figure_routing_to_get_metric():
    desc = _report_description()
    assert "get_metric" in desc
    assert "single figure" in desc.lower()
    assert "whole report" in desc.lower()


def test_get_report_sends_cash_and_net_profit_to_reports_not_get_metric():
    import re

    desc = _report_description()
    figures = " ".join(re.findall(r"\(([^)]*)\)", desc)).lower()
    assert "cash" not in figures
    assert "profit as sales less the cost of goods sold" in figures
    lower = desc.lower()
    assert "account_balances" in desc
    assert "balance_sheet" in desc
    assert "profit_and_loss" in desc
    assert "net profit" in lower
    assert "cash" in lower or "bank balance" in lower


def test_profit_title_and_definition_say_sales_less_cost():
    load_plugins()
    profit = REGISTRY.metrics["profit"]
    assert "sales less" in profit.title.lower()
    assert "cost of goods sold" in profit.title.lower()
    assert "gross" in profit.title.lower()
    assert "sales less" in profit.definition.lower()
    assert "cost of goods sold" in profit.definition.lower()
    assert "net profit" in profit.definition.lower()
    offered = _metric_description()
    assert "profit = " in offered
    assert "cost of goods sold" in offered.lower()


def _fresh_books():
    load_plugins()
    engine = empty_books()
    create_own_books(engine)
    mark_demo(engine, EVAL_MARK)
    return engine


def _post(engine, owner, monkeypatch, action, fields, today):
    monkeypatch.setenv("ERPCLAW_TODAY", today)
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    engine = _fresh_books()
    try:
        owner = door.person(engine)
        _post(engine, owner, monkeypatch, "set_up_company",
              {"name": "Foreign Profit Co", "currency": "USD",
               "fiscal_year_start_month": 1, "date_order": "MDY",
               "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01")
        yield engine, owner
    finally:
        drop_everything(engine)
        engine.dispose()


def test_other_answer_names_the_report_that_holds_the_figure(books, monkeypatch):
    engine, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    read = door.act(engine, "get_metric", {"metric": "other"}, owner)
    assert read["kind"] == "read", read
    assert read["data"] == {"known": False}
    text = read["text"]
    assert "doesn't track that measure yet" in text
    assert "get_report" in text
    assert "account_balances" in text or "balance_sheet" in text
    assert "profit_and_loss" in text


def test_profit_foreign_sale_counts_at_books_amount(books, monkeypatch):
    engine, owner = books
    _post(engine, owner, monkeypatch, "add_customer", {"name": "Berlin Dental"}, "2025-01-01")
    _post(engine, owner, monkeypatch, "add_item",
          {"name": "Checkup Kit", "price": "868.00", "unit": "each",
           "kind": "stock", "valuation_method": "fifo"}, "2025-01-01")
    _post(engine, owner, monkeypatch, "record_opening_stock",
          {"lines": [{"item": "Checkup Kit", "warehouse": "Main Warehouse",
                       "quantity": "1", "rate": "500.00"}]}, "2025-01-01")
    _post(engine, owner, monkeypatch, "set_exchange_rate",
          {"currency": "EUR", "rate": "1.085", "date": INVOICE_DAY}, INVOICE_DAY)
    _post(engine, owner, monkeypatch, "create_invoice",
          {"customer": "Berlin Dental",
           "items": [{"item": "Checkup Kit", "quantity": "1", "rate": "800.00"}],
           "currency": "EUR"}, INVOICE_DAY)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    read = door.act(engine, "get_metric",
                    {"metric": "profit",
                     "period": {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}},
                    owner)
    assert read["kind"] == "read", read
    assert read["data"]["value"] == "368.00", read
    assert read["data"]["rows"] == [{"name": "Sales", "value": "868.00"},
                                    {"name": "Cost of goods sold", "value": "500.00"}], read
    assert "sales less" in read["text"].lower()
