"""Scenarios for chart writes that move no money."""


def add_account(request, engine):
    return ({"name": "Fuel costs", "parent": "6000"},
            "Add an account for fuel costs under expenses.")


def change_account(request, engine):
    """A second card account, added through its card, then given the credit card role."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_account"],
                             {"name": "Business Visa", "parent": "2000", "number": "2181"})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"account": "Business Visa", "role": "credit_card"},
            "Mark Business Visa as a credit card account.")


def merge_accounts(request, engine):
    """Two expense accounts, each added through its card, then the older one merged into the newer."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    for name, number in (("Old travel", "6020"), ("Travel", "6030")):
        card = approvals.propose(engine, REGISTRY.contracts["add_account"],
                                 {"name": name, "parent": "6000", "number": number})
        out = approvals.approve(engine, card.approval_id, card.digest)
        assert out.status == "committed", out
    return ({"source": "6020", "target": "6030"},
            "Merge Old travel into Travel.")


NO_MONEY_SCENARIOS = {"add_account": add_account, "change_account": change_account,
                      "merge_accounts": merge_accounts}
