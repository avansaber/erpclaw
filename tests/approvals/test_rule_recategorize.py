"""A posting moved to another account is a journal entry: a rule for journal entries holds it.

The demo books are in USD: 6100 and 6200 are expense accounts. The owner records expenses; Max, a manager, moves
them from 6100 to 6200. A manager may approve a move of his own that no rule holds.
"""
from __future__ import annotations

from erpclaw_core import door
from conftest import IS_SQLITE_RUN
from approvals.test_rule_bands import MANAGER, _person
from approvals.test_rule_kinds import _card, _do, _max_refused, _needs, _yes


def _expense(engine, owner: dict, amount: str) -> str:
    return _do(engine, owner, "record_expense", {"amount": amount, "account": "6100"})["data"]["number"]


def _move(engine, max_: dict, voucher: str) -> dict:
    return _card(engine, max_, "recategorize_transaction", {"voucher": voucher, "line": 1, "account": "6200"})


def _held_for_owner(engine, card: dict, owner: dict, max_: dict, words: str) -> None:
    needs = _needs(engine, card)
    assert (needs.get("amount"), needs.get("approvers"), needs.get("waits_for")) == (
        "5000.00", [owner["id"]], words), needs
    assert card["approvable"] is False
    _max_refused(engine, card, max_)
    _yes(engine, owner, card)


def test_a_journal_rule_holds_a_posting_moved_to_another_account(engine):
    """A rule: journal entries from 1,000.00 wait for the owner. Max's move of an expense of 5,000.00 waits for the
    owner and his own Yes is refused; his move of an expense of 900.00 is as before: no rule holds it."""
    owner = door.person(engine)
    max_ = _person(engine, "Max", MANAGER)
    _do(engine, owner, "set_approval_rule", {"document": "record_journal", "from_amount": "1000.00",
                                             "approver": "owner"})
    large, small = _expense(engine, owner, "5000.00"), _expense(engine, owner, "900.00")
    _held_for_owner(engine, _move(engine, max_, large), owner, max_, "the owner (journal entries from 1,000.00)")
    below = _move(engine, max_, small)
    needs = _needs(engine, below)
    assert (needs.get("amount"), needs.get("approvers")) == ("900.00", None), needs
    _yes(engine, owner if IS_SQLITE_RUN else max_, below)  # file books: only the owner says Yes at the door


def test_a_rule_for_moving_a_posting_itself_goes_on_working(engine):
    """A rule the owner set for recategorize_transaction from 1,000.00 still holds Max's move of 5,000.00 for the
    owner."""
    owner = door.person(engine)
    max_ = _person(engine, "Max", MANAGER)
    _do(engine, owner, "set_approval_rule", {"document": "recategorize_transaction", "from_amount": "1000.00",
                                             "approver": "owner"})
    _held_for_owner(engine, _move(engine, max_, _expense(engine, owner, "5000.00")), owner, max_,
                    "the owner (journal entries from 1,000.00)")
