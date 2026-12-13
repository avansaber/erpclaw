"""Money scenario for the manual journal the journal plugin posts."""


def record_journal(request, engine):
    return ({"memo": "Reclassify the October electricity top-up.",
             "lines": [{"account": "6200", "debit": "300.00"},
                       {"account": "1100", "credit": "300.00"}]},
            "Book a journal moving 300.00 from bank to electricity.")


def reverse_journal(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["record_journal"], {
        "lines": [{"account": "6200", "debit": "300.00"}, {"account": "1100", "credit": "300.00"}]})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"journal": out.data["number"]}, f"Undo journal {out.data['number']}.")


MONEY_SCENARIOS = {"record_journal": record_journal, "reverse_journal": reverse_journal}
