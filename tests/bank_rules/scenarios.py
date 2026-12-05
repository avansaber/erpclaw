"""No-money scenarios for the bank rule writes."""

from __future__ import annotations


def add_bank_rule(request, engine):
    return ({"name": "Fees", "text": "fee", "direction": "out",
             "entry_kind": "expense", "account": "6300"},
            "Add a bank rule called Fees for office supplies.")


def change_bank_rule(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_bank_rule"],
                             {"name": "Fees", "text": "fee", "direction": "out",
                              "entry_kind": "expense", "account": "6300"})
    done = approvals.approve(engine, card.approval_id, card.digest)
    assert done.status == "committed", done
    return ({"rule": "Fees", "active": False},
            "Switch off the bank rule called Fees.")


NO_MONEY_SCENARIOS = {"add_bank_rule": add_bank_rule,
                      "change_bank_rule": change_bank_rule}
