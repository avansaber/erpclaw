"""Scenarios for the supplier bills of the purchases plugin: the money ones post, deleting a draft posts
nothing."""


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def record_bill(request, engine):
    _run(engine, "add_supplier", {"name": "Lakeside Paper Supply"})
    return ({"supplier": "Lakeside Paper Supply", "date": "2026-10-16",
             "lines": [{"account": "Electricity", "amount": "250.00"}]},
            "Record a 250.00 bill from Lakeside Paper Supply for electricity.")


def submit_bill(request, engine):
    _run(engine, "add_supplier", {"name": "Lakeside Paper Supply"})
    out = _run(engine, "record_bill",
               {"supplier": "Lakeside Paper Supply", "date": "2026-10-16",
                "lines": [{"account": "Electricity", "amount": "250.00"}],
                "submit": False})
    return ({"bill": out.data["number"]}, f"Submit draft bill {out.data['number']}.")


def _bill(engine, submit: bool) -> str:
    _run(engine, "add_supplier", {"name": "Lakeside Paper Supply"})
    out = _run(engine, "record_bill",
               {"supplier": "Lakeside Paper Supply", "date": "2026-10-16",
                "lines": [{"account": "Electricity", "amount": "250.00"}],
                "submit": submit})
    return out.data["number"]


def cancel_bill(request, engine):
    number = _bill(engine, submit=True)
    return ({"bill": number}, f"Cancel bill {number}.")


def delete_draft_bill(request, engine):
    number = _bill(engine, submit=False)
    return ({"bill": number}, f"Delete draft bill {number}.")


NO_MONEY_SCENARIOS = {"delete_draft_bill": delete_draft_bill}

MONEY_SCENARIOS = {"record_bill": record_bill, "submit_bill": submit_bill, "cancel_bill": cancel_bill}
