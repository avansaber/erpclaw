"""The two move-in closers as registered tools: names, areas and shapes."""
from __future__ import annotations

import re

from erpclaw_core.contracts import no_date_reason_problem
from erpclaw_move_in import sign_off, verify

NAME_RULE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def test_verify_registers_a_read_with_its_area():
    assert verify.CONTRACT.name == "movein_verify"
    assert verify.CONTRACT.plugin == "move_in"
    assert verify.CONTRACT.effect == "read"
    assert verify.CONTRACTS == [verify.CONTRACT]
    assert verify.MoveinVerify.model_validate({}) == verify.MoveinVerify()
    schema = verify.CONTRACT.tool_schema()
    assert schema["function"]["name"] == "movein_verify"
    assert verify.DECLARES["tool_areas"] == {"movein_verify": {"area": "move_in", "place": 90}}
    assert verify.DECLARES["uses"] == []
    assert verify.DECLARES["approval_amounts"] == []
    assert no_date_reason_problem(verify.CONTRACT) is None


def test_sign_off_registers_a_dateless_write_with_its_area_and_uses():
    assert sign_off.CONTRACT.name == "movein_sign_off"
    assert sign_off.CONTRACT.plugin == "move_in"
    assert sign_off.CONTRACT.effect == "write"
    assert sign_off.CONTRACT.moves_money is True
    assert sign_off.CONTRACTS == [sign_off.CONTRACT]
    inp = sign_off.MoveinSignOff.model_validate({})
    assert inp.takes_no_date(None) is True
    schema = sign_off.CONTRACT.tool_schema()
    assert schema["function"]["name"] == "movein_sign_off"
    assert sign_off.DECLARES["tool_areas"] == {"movein_sign_off": {"area": "move_in", "place": 100}}
    assert sign_off.DECLARES["uses"] == ["journal.preview_entry?", "journal.make_entry?", "sales.old_invoices?",
                                         "payroll_import.map_accounts?", "core.write_earlier_books?"]
    assert sign_off.DECLARES["approval_amounts"] == ["movein_sign_off"]
    assert no_date_reason_problem(sign_off.CONTRACT) is None


def test_verify_amount_names_follow_the_name_rule():
    assert verify.CONTRACT.amounts == (
        "source_debit", "source_credit", "books_debit", "books_credit", "clearing",
        "open_invoices", "receivables", "open_bills", "payables", "stock_source",
        "stock_books", "source", "books", "source_net_debit", "source_net_credit",
        "equity_by_hand", "undone_invoices", "undone_bills", "by_hand")
    for name in verify.CONTRACT.amounts:
        assert NAME_RULE.match(name), name
    # Listed in approval_amounts, so it declares the amount its card can require approval for.
    assert sign_off.CONTRACT.amounts == ("total",)
