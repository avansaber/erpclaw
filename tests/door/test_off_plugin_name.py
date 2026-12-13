"""The words a person meets when the books lack what a tool needs.

A tool of a switched-off plugin is answered with the offer to switch that
plugin on, naming it. Books with no company, or no owner, are refused with
words that name the one tool these books offer, set_up_company, and never a
command line.

Tests 1 to 3 of the no-company words:
- test_tool_to_off_plugin_names_the_off_plugin: test 1, a guard that holds before and after.
- test_no_company_names_setup: test 2, with the tools-list guard.
- test_no_owner_names_setup: test 3.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, plugins, principals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx

NO_COMPANY = "No company is set up yet. The only tool is set_up_company."
NO_OWNER = "These books have no owner principal. The only tool is set_up_company."

OFF = "tax"
TOOL = "list_tax_rates"


def _offered(engine, person) -> list[str]:
    return [entry["function"]["name"] for entry in door.tools(engine, person)]


def _cards_for(engine, contract: str) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.approval.c.id).where(m.approval.c.contract == contract)).all())


@pytest.fixture
def stopped_books():
    """Books whose first start stopped after the schema: no company row, no owner principal."""
    plugins.load_plugins()
    eng = empty_books()
    try:
        db.create_all(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def test_tool_to_off_plugin_names_the_off_plugin(engine):
    """Test 1 (guard): the owner asks for a tool of a switched-off plugin; the door offers to switch that plugin
    on, by its own name, and answers nothing else; the offer's next step is a card that, once approved, brings
    the tool back."""
    owner = door.person(engine)
    with engine.begin() as conn:
        plugins.disable_plugin(conn, OFF)
    assert plugins.REGISTRY.contract_plugin[TOOL] == OFF
    assert TOOL not in _offered(engine, owner)

    answer = door.act(engine, TOOL, {}, owner)
    assert answer["kind"] == "switch_on", answer
    assert answer["action"] == TOOL
    assert answer["plugin"] == OFF
    assert answer["next_action"] == "switch_on_plugin"
    assert answer["next_fields"] == {"plugin": OFF}
    title = plugins.REGISTRY.plugins[OFF].title
    assert answer["text"] == f"{title} is not switched on in these books. A card can switch it on."

    card = door.act(engine, answer["next_action"], answer["next_fields"], owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted

    assert TOOL in _offered(engine, owner)
    again = door.act(engine, TOOL, {}, owner)
    assert again["kind"] == "read", again


def test_no_company_names_setup(stopped_books):
    """Test 2, with the tools-list guard: books with no company offer set_up_company only, and the company
    lookup every tool makes refuses no_company with words that name set_up_company."""
    assert _offered(stopped_books, None) == ["set_up_company"]
    assert door.books(stopped_books)["set_up"] is False

    with db.read_only(stopped_books) as conn:
        with pytest.raises(Refusal) as refused:
            company_ctx(conn)
    assert refused.value.code == "no_company"
    assert refused.value.message == NO_COMPANY
    assert "erpclaw init" not in refused.value.message


def test_no_owner_names_setup(stopped_books):
    """Test 3: books with no owner principal. Preparing the set-up card as the owner, and the owner lookup
    itself, refuse no_owner with words that name set_up_company; no card is made."""
    setup = plugins.REGISTRY.contracts["set_up_company"]
    with pytest.raises(Refusal) as refused:
        approvals.propose(stopped_books, setup, {"name": "Harbour Bakery", "currency": "EUR"})
    assert refused.value.code == "no_owner"
    assert refused.value.message == NO_OWNER
    assert "erpclaw init" not in refused.value.message
    assert _cards_for(stopped_books, "set_up_company") == 0

    with db.read_only(stopped_books) as conn:
        with pytest.raises(Refusal) as looked_up:
            principals.owner(conn)
    assert (looked_up.value.code, looked_up.value.message) == ("no_owner", NO_OWNER)
