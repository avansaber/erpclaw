"""The switch_on_plugin description says calling it only prepares a card."""
from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core.plugins import REGISTRY


def _new_books():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                             {"name": "Stark Manufacturing", "currency": "USD",
                              "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
    assert card.status == "card", (card.status, card.text)
    assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
    return eng


def _description(eng, owner):
    tools = {t["function"]["name"]: t for t in door.tools(eng, owner)}
    return tools["switch_on_plugin"]["function"]["description"]


def test_switch_on_description_says_card_only():
    eng = _new_books()
    try:
        desc = _description(eng, door.person(eng))
        assert "only prepares a card for the owner" in desc
        assert "nothing is switched on until the owner approves it" in desc
        assert "declining changes nothing" in desc
        assert "prepare this card at once instead of asking the owner whether to" in desc
    finally:
        drop_everything(eng)
        eng.dispose()
