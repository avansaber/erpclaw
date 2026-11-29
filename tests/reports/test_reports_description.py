"""The offered get_report description does not compete with get_metric.

For a single figure (sales, profit), get_metric is expected;
Haiku sent get_report and Sonnet missed get_metric. The get_report tool
description must say it returns a whole report and name get_metric for a
single figure. It describes the tool only (rule 6): no rule on owner text.
"""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins


def _description() -> str:
    """The description the model sees for get_report: what door.tools serves."""
    load_plugins()
    return REGISTRY.contracts["get_report"].tool_schema()["function"]["description"]


def test_get_report_names_get_metric_for_a_single_figure():
    desc = _description()
    assert "get_metric" in desc
    assert "single figure" in desc.lower()


def test_get_report_says_it_returns_a_whole_report():
    desc = _description().lower()
    assert "whole report" in desc
    for phrase in ("profit and loss", "balance sheet", "cash flow",
                   "trial balance", "ledger", "aged",
                   "customer", "supplier"):
        assert phrase in desc, phrase


def test_get_report_description_has_no_rule_on_owner_text():
    desc = _description().lower()
    assert "owner" not in desc
