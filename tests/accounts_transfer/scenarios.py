"""Money scenario for the bank move the transfer plugin posts."""


def record_transfer(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_cash_account"], {})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"source": "1100", "destination": "Cash on Hand", "amount": "100.00"},
            "Move 100.00 from the bank to cash on hand.")


def reverse_transfer(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    fields, _ = record_transfer(request, engine)
    card = approvals.propose(engine, REGISTRY.contracts["record_transfer"], fields)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"transfer": out.data["number"]}, f"Undo transfer {out.data['number']}.")


MONEY_SCENARIOS = {"record_transfer": record_transfer, "reverse_transfer": reverse_transfer}
