"""Scenarios for the bill hold of the purchases plugin: holding and releasing move no posting, only the
wait on the payable item and the bill's held words."""

SUPPLIER = "Lakeside Paper Supply"


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _submitted_bill(engine) -> str:
    _run(engine, "add_supplier", {"name": SUPPLIER})
    out = _run(engine, "record_bill",
               {"supplier": SUPPLIER, "date": "2026-10-16",
                "lines": [{"account": "Electricity", "amount": "250.00"}]})
    return out.data["number"]


def hold_bill(request, engine):
    number = _submitted_bill(engine)
    return ({"bill": number, "reason": "count looks short"},
            f"Hold bill {number}, the count looks short.")


def release_bill(request, engine):
    number = _submitted_bill(engine)
    _run(engine, "hold_bill", {"bill": number, "reason": "count looks short"})
    return ({"bill": number}, f"Release bill {number}, the count checks out.")


NO_MONEY_SCENARIOS = {"hold_bill": hold_bill, "release_bill": release_bill}

NO_MONEY_UPDATES = {
    "hold_bill": {"supplier_payable": ("on_hold", "hold_until"), "purchase_bill": ("hold_reason",)},
    "release_bill": {"supplier_payable": ("on_hold", "hold_until"), "purchase_bill": ("hold_reason",)},
}
