"""Valid calls for the tax writes that move no money (tests/test_moves_money.py)."""
from datetime import timedelta


def add_tax_rate(request, engine):
    return ({"name": "OH-ST-6", "kind": "sale", "rate": "6"},
            "Add 6 percent Ohio sales tax for sales.")


def change_tax_rate(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.common import company_ctx
    from erpclaw_core.plugins import REGISTRY

    with engine.connect() as conn:
        today = company_ctx(conn).today
    card = approvals.propose(engine, REGISTRY.contracts["add_tax_rate"], {"name": "OH-ST-6", "rate": "6"})
    approvals.approve(engine, card.approval_id, card.digest)
    return ({"tax": "OH-ST-6", "rate": "7", "start": (today + timedelta(days=1)).isoformat()},
            "Change OH-ST-6 to 7 percent from tomorrow.")


def set_customer_tax_exempt(request, engine):
    return ({"customer": "Hooli", "exempt": True}, "Mark Hooli exempt from tax.")


def set_item_tax(request, engine):
    return ({"normal_tax": True, "no_tax": True}, "These books charge no tax as a rule.")


NO_MONEY_SCENARIOS = {"add_tax_rate": add_tax_rate, "change_tax_rate": change_tax_rate,
                      "set_customer_tax_exempt": set_customer_tax_exempt, "set_item_tax": set_item_tax}


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _ohst6(engine):
    _run(engine, "add_tax_rate", {"name": "OH-ST-6", "kind": "sale", "rate": "6"})


def record_tax_payment(request, engine):
    _ohst6(engine)
    return ({"tax": "OH-ST-6", "amount": "1000.00"},
            "Record a 1000.00 payment of OH-ST-6 to the tax office.")


def record_tax_refund(request, engine):
    _ohst6(engine)
    return ({"tax": "OH-ST-6", "amount": "50.00"},
            "Record a 50.00 refund of OH-ST-6 from the tax office.")


def reverse_tax_payment(request, engine):
    _ohst6(engine)
    out = _run(engine, "record_tax_payment", {"tax": "OH-ST-6", "amount": "1000.00"})
    return ({"payment": out.data["number"], "reason": "recorded twice"},
            f"Reverse tax payment {out.data['number']}: recorded twice.")


MONEY_SCENARIOS = {"record_tax_payment": record_tax_payment, "record_tax_refund": record_tax_refund,
                   "reverse_tax_payment": reverse_tax_payment}
