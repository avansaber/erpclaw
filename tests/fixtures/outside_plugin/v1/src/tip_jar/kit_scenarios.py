"""The kit's scenarios for the tip jar: one function per write.

Each function takes the books and returns the card's arguments with the
owner's words. The thank scenario records a fresh tip first, so every play
thanks a tip that was not thanked yet.
"""
from erpclaw_plugin_kit.play import play

from .tips import RECORD


def _recorded_tip_number(engine) -> str:
    args, _ = record_tip_scenario(engine)
    _, posted = play(engine, RECORD, args)
    return posted["data"]["number"]


def record_tip_scenario(engine):
    return ({"amount": "25.00", "cash_account": "Bank", "income_account": "Sales"},
            "Record a tip of 25.00 received in cash.")


def thank_tip_scenario(engine):
    number = _recorded_tip_number(engine)
    return ({"tip": number}, f"Thank the giver of tip {number}.")


KIT_SCENARIOS = {"tip_jar_record_tip": record_tip_scenario,
                 "tip_jar_thank_tip": thank_tip_scenario}
