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


NO_MONEY_SCENARIOS = {"add_account": add_account, "change_account": change_account}
