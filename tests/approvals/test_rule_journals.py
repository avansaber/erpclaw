"""A journal entry is its own kind of document: a rule for journal entries holds it.

The demo books are in USD: 1100 is the bank, 1200 money customers owe, 2100 money owed to suppliers, 6100 an
expense. A journal line has no party, so a journal can make no supplier payment, bill, invoice or credit: the books
refuse its line on the receivable or the payable account. What a journal can do is pay an expense from the bank,
and a rule for journal entries holds that.
"""
from __future__ import annotations

import json

from erpclaw_approvals.rules import JOURNALS_LINE
from erpclaw_core import door
from approvals.test_rule_bands import MANAGER, _person
from approvals.test_rule_kinds import _max_refused, _needs, _yes


def _journal(debit_account: str, credit_account: str, amount: str) -> dict:
    return {"date": "2026-10-26", "lines": [{"account": debit_account, "debit": amount},
                                            {"account": credit_account, "credit": amount}]}


def _texts(card: dict) -> str:
    return json.dumps(card)


def test_a_journal_rule_holds_an_expense_from_the_bank_and_no_journal_touches_a_party_account(engine):
    """A rule for journal entries from 1,000.00 for the owner. Max's journal of 2,000.00 from the bank to an
    expense waits for the owner and his own Yes is refused. His journal on the payable or the receivable account is
    refused at once. The card of a rule for expenses says that journal entries are their own kind; the card of a
    rule for journal entries does not."""
    owner = door.person(engine)
    max_ = _person(engine, "Max", MANAGER)
    rule = door.act(engine, "set_approval_rule", {"document": "record_journal", "from_amount": "1000.00",
                                                  "approver": "owner"}, owner)
    assert rule["kind"] == "card" and JOURNALS_LINE not in _texts(rule), rule
    _yes(engine, owner, rule)

    held = door.act(engine, "record_journal", _journal("6100", "1100", "2000.00"), max_)
    assert held["kind"] == "card", held
    needs = _needs(engine, held)
    assert needs.get("approvers") == [owner["id"]], needs
    assert held["approvable"] is False
    _max_refused(engine, held, max_)

    for debit, credit, code in (("6100", "2100", "payable_needs_party"), ("2100", "1100", "payable_needs_party"),
                                ("1200", "1100", "receivable_needs_party"), ("6100", "1200", "receivable_needs_party")):
        out = door.act(engine, "record_journal", _journal(debit, credit, "2000.00"), max_)
        assert (out["kind"], out.get("code")) == ("refusal", code), (debit, credit, out)

    for document in ("record_expense", "pay_supplier", "record_transfer"):
        card = door.act(engine, "set_approval_rule", {"document": document, "from_amount": "1000.00",
                                                      "approver": "owner"}, owner)
        assert card["kind"] == "card", card
        assert JOURNALS_LINE in _texts(card), (document, card)
