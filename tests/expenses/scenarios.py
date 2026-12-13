"""Money scenario for the spend the expenses plugin posts."""


def record_expense(request, engine):
    return ({"amount": "45.00", "account": "Electricity", "note": "October electricity top-up."},
            "Record 45.00 spent on electricity.")


def reverse_expense(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["record_expense"], {"amount": "120.00", "account": "Rent"})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"expense": out.data["number"]}, f"Undo expense {out.data['number']}.")


MONEY_SCENARIOS = {"record_expense": record_expense, "reverse_expense": reverse_expense}
