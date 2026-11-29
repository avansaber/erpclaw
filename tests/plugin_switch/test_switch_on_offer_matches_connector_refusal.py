"""`switch_on_plugin` is not offered for a second message connector.

The card refuses a message connector while another is on
(`message_connector_installed`), so the offer matches the refusal: with
`email_folder` on, `email` is not listed; with neither on, both are offered.
"""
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


def _by_name(eng, owner):
    return {t["function"]["name"]: t for t in door.tools(eng, owner)}


def test_offer_lists_both_connectors_when_neither_is_on_then_hides_the_second():
    eng = _new_books()
    try:
        owner = door.person(eng)
        tools = _by_name(eng, owner)
        prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
        assert "email" in prop["enum"], prop["enum"]
        assert "email_folder" in prop["enum"], prop["enum"]
        card = door.act(eng, "switch_on_plugin", {"plugin": "email_folder"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        tools = _by_name(eng, owner)
        prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
        assert "email" not in prop["enum"], prop["enum"]
        assert "email:" not in prop["description"]
        refused = door.act(eng, "switch_on_plugin", {"plugin": "email"}, owner)
        assert refused["kind"] == "refusal", refused
        assert refused["code"] == "message_connector_installed"
    finally:
        drop_everything(eng)
        eng.dispose()
