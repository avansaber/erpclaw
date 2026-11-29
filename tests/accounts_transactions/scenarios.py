"""Money scenario for the line move the transactions plugin posts."""


def recategorize_transaction(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["record_journal"],
                             {"lines": [{"account": "6300", "debit": "300.00"},
                                         {"account": "1100", "credit": "300.00"}]})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"voucher": out.data["number"], "line": 1, "account": "6200"},
            f"Move {out.data['number']} line 1 from office supplies to electricity.")


MONEY_SCENARIOS = {"recategorize_transaction": recategorize_transaction}
