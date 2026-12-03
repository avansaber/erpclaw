"""The money scenario of the move-in sign-off.

The books hold one committed batch, and a journal on the books' start leaves
the temporary opening account with a credit balance of 500.00, so the
sign-off posts its journal into opening balance equity. The journal goes
through its own card. Made-up books only.
"""
from __future__ import annotations

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import books_start
from move_in_support import plant_batch


def movein_sign_off(request, engine):
    plant_batch(engine, "customers")
    with engine.connect() as conn:
        start = books_start(company_ctx(conn))
    card = approvals.propose(engine, REGISTRY.contracts["record_journal"], {
        "date": start.isoformat(), "memo": "Opening cash brought in through temporary opening.",
        "lines": [{"account": "1100", "debit": "500.00"}, {"account": "1910", "credit": "500.00"}]})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return {}, "Sign off the move."


MONEY_SCENARIOS = {"movein_sign_off": movein_sign_off}
