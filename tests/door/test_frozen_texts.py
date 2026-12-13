"""The texts left unchanged, and the transfer account texts.

Only the texts that no later change touches: the system text
(`chatside/system.md` lines 4, 5, 7 and 8, mirrored byte for byte in
`chatside/customer-opencode.json`) and the `get_metric` "other" answer.
The `record_transfer` source and destination texts name the bank or cash
account the money leaves or goes to. The rest
(record_expense, add_account parent, add_item, create_invoice and estimate
rates, record_bill, record_journal) are not covered here. Rule 9: one text for
every model.
"""
from __future__ import annotations

import json
from pathlib import Path

from erpclaw_core.core_contracts import GetMetric, get_metric
from erpclaw_core.plugins import REGISTRY, load_plugins

REPO = Path(__file__).resolve().parents[2]
TRANSFER_SOURCE = ("The bank or cash account the money leaves, as the owner named it: "
                   "its name in the owner's words (e.g. bank, cash), or its number if "
                   "the owner said one. Never send the number and the name together.")
TRANSFER_DESTINATION = ("The bank or cash account the money goes to, as the owner named it: "
                        "its name in the owner's words (e.g. bank, cash), or its number if "
                        "the owner said one. Never send the number and the name together.")


def _system_lines() -> list[str]:
    return (REPO / "chatside" / "system.md").read_text(encoding="utf-8").splitlines()


def test_system_line_4_reads_again_for_each_question():
    line = _system_lines()[3]
    assert line.startswith("- For a question about the books,")
    assert "also when an earlier answer in this chat seems to hold it" in line
    assert "Do not work out a figure yourself." in line
    assert "For each new question, call a read tool again." in line


def test_system_line_5_calls_the_tool_even_when_a_refusal_is_expected():
    line = _system_lines()[4]
    assert ("call the one tool that fits, even when you believe "
            "the books will refuse it.") in line


def test_system_line_7_keeps_what_the_person_said_after_a_refusal():
    line = _system_lines()[6]
    assert ("Do not drop or change what the person said to get past the refusal: "
            "the person decides.") in line


def test_system_line_8_routes_a_missing_tool_and_forbids_stand_ins():
    line = _system_lines()[7]
    assert line == ("- When no tool fits, say so in one sentence and change nothing. "
                    "A plugin that is off may add the tool: then prepare the "
                    "switch_on_plugin card. Never use a tool for a purpose that its "
                    "description does not name.")


def test_customer_json_holds_system_md_byte_for_byte():
    cfg = json.loads((REPO / "chatside" / "customer-opencode.json").read_text(encoding="utf-8"))
    system = cfg["agents"]["erpclaw"]["system"]
    assert system.encode("utf-8") == (REPO / "chatside" / "system.md").read_bytes()


def test_record_transfer_source_and_destination_name_the_bank_or_cash_account():
    load_plugins()
    props = REGISTRY.contracts["record_transfer"].tool_schema()["function"]["parameters"]["properties"]
    assert props["source"]["description"] == TRANSFER_SOURCE
    assert props["destination"]["description"] == TRANSFER_DESTINATION


def test_get_metric_other_answer_points_to_reports_then_to_a_plugin_off():
    load_plugins()
    assert "other" not in REGISTRY.metrics
    read = get_metric(None, GetMetric(metric="other"))
    assert read.data == {"known": False}
    assert "doesn't track that measure yet" in read.text
    assert "get_report" in read.text
    assert "account_balances" in read.text or "balance_sheet" in read.text
    assert "profit_and_loss" in read.text
    assert "a plugin that is switched off may add it (list_plugins)" in read.text
