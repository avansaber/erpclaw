"""Money scenario for request_deposit: a 20 percent deposit on an open quote, posted to a liability account."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def request_deposit(request, engine):
    _run(engine, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    out = _run(engine, "create_estimate",
               {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "10"}]})
    return ({"estimate": out.data["number"], "percent": 20, "account": "2160"},
            f"Ask Hooli for a 20 percent deposit on quote {out.data['number']}, held in account 2160.")


MONEY_SCENARIOS = {"request_deposit": request_deposit}
