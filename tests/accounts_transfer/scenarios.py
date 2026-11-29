"""Money scenario for the bank move the transfer plugin posts."""


def record_transfer(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["add_cash_account"], {})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"source": "1100", "destination": "Cash on Hand", "amount": "100.00"},
            "Move 100.00 from the bank to cash on hand.")


MONEY_SCENARIOS = {"record_transfer": record_transfer}
