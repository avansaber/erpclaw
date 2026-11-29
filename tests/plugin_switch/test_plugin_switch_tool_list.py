"""The tool list says which switched-off plugin adds what the owner asks for."""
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


def test_switch_on_lists_off_plugins_with_what_each_adds():
    eng = _new_books()
    try:
        owner = door.person(eng)
        tools = _by_name(eng, owner)
        assert "switch_on_plugin" in tools
        prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
        for name in ("exchange_rates", "manufacturing", "email", "email_folder"):
            assert name in prop["enum"], prop["enum"]
        assert "sales" not in prop["enum"]
        assert "stock" not in prop["enum"]
        assert "Looking up exchange rates." in prop["description"]
        assert "exchange_rates: Exchange rates. Looking up exchange rates." in prop["description"]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_switch_on_approved_removes_plugin_and_offers_its_action():
    eng = _new_books()
    try:
        owner = door.person(eng)
        card = door.act(eng, "switch_on_plugin", {"plugin": "exchange_rates"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        tools = _by_name(eng, owner)
        assert "get_exchange_rate" in tools
        prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
        assert "exchange_rates" not in prop["enum"]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_switch_on_absent_when_every_plugin_is_on():
    from sqlalchemy import update

    from erpclaw_core import models as m

    eng = _new_books()
    try:
        # email and email_folder cannot both be enabled through enable_plugin
        # (one mail connector), so force every record on to test the empty list.
        with eng.begin() as conn:
            conn.execute(update(m.plugin_install).values(status="installed"))
        owner = door.person(eng)
        tools = _by_name(eng, owner)
        assert "switch_on_plugin" not in tools
    finally:
        drop_everything(eng)
        eng.dispose()


def test_switch_on_and_list_plugins_name_each_other():
    eng = _new_books()
    try:
        owner = door.person(eng)
        tools = _by_name(eng, owner)
        assert "list_plugins" in tools["switch_on_plugin"]["function"]["description"]
        assert "switch_on_plugin" in tools["list_plugins"]["function"]["description"]
    finally:
        drop_everything(eng)
        eng.dispose()
