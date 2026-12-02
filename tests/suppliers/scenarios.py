"""Scenarios for the supplier record: setting a bank account posts nothing."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def set_supplier_bank(request, engine):
    _run(engine, "add_supplier", {"name": "Lakeside Paper Supply"})
    return ({"supplier": "Lakeside Paper Supply", "label": "main",
             "iban": "DE75512108001245126199", "bic": "BFSWDE33"},
            "Set the main bank account of Lakeside Paper Supply.")


NO_MONEY_SCENARIOS = {"set_supplier_bank": set_supplier_bank}
