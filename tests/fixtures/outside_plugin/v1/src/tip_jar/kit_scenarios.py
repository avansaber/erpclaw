"""The kit's scenarios for the tip jar: one function per write.

Each function takes the books and returns the card's arguments with the
owner's words. The thank scenario records a fresh tip first, so every play
thanks a tip that was not thanked yet.
"""
from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY


def _recorded_tip_number(engine) -> str:
    contract = REGISTRY.contracts["tip_jar_record_tip"]
    card = approvals.propose(engine, contract,
                             {"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
                             owner_words="Record a tip of 25.00 received in cash.")
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    return out.data["number"]


def record_tip_scenario(engine):
    return ({"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
            "Record a tip of 25.00 received in cash.")


def thank_tip_scenario(engine):
    number = _recorded_tip_number(engine)
    return ({"tip": number}, f"Thank the giver of tip {number}.")


KIT_SCENARIOS = {"tip_jar_record_tip": record_tip_scenario,
                 "tip_jar_thank_tip": thank_tip_scenario}
