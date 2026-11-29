"""The card carries Adds and Connects to, no amount, and posts nothing."""
from conftest import drop_everything, empty_books
from erpclaw_core import approvals, setup
from erpclaw_core.plugins import REGISTRY


def test_switch_on_card_rows_amounts_and_books():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                                 {"name": "Stark Manufacturing", "currency": "USD",
                                  "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
        assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
        card = approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "manufacturing"})
        assert card.status == "card", (card.status, card.text)
        lines = card.card["lines"]
        assert [label for label, _ in lines[1:]] == ["Adds", "Connects to", "What is sent", "From", "Your books"]
        assert dict(lines)["Adds"] == "Recipes for what each product is made of."
        assert dict(lines)["Connects to"] == "Nothing outside this computer."
        assert card.card["amounts"] == []
        assert card.card["books"] == ["Nothing is posted."]
    finally:
        drop_everything(eng)
        eng.dispose()
