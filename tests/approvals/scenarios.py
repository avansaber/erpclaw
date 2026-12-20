"""Scenarios for the approval rule cards of the approvals app: setting a rule stores one row and removing it deletes
that row; both post nothing. The owner is the approver, so the scenarios need no other person."""
RULE = {"document": "record_bill", "from_amount": "1000.00", "approver": "owner"}


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def set_approval_rule(request, engine):
    return (dict(RULE), "Bills from 1,000.00 wait for me.")


def remove_approval_rule(request, engine):
    _run(engine, "set_approval_rule", dict(RULE))
    return ({"document": "record_bill", "from_amount": "1000.00"},
            "Remove the rule for bills from 1,000.00.")


NO_MONEY_SCENARIOS = {"set_approval_rule": set_approval_rule, "remove_approval_rule": remove_approval_rule}
