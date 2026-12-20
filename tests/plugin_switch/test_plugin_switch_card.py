"""The switch_on_plugin card, and approval flips the row to installed."""
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, models as m, setup
from erpclaw_core.plugins import REGISTRY


def test_switch_on_manufacturing_card_then_approval():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                                 {"name": "Stark Manufacturing", "currency": "USD",
                                  "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
        assert card.status == "card", (card.status, card.text)
        assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
        card = approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "manufacturing"})
        assert card.status == "card", (card.status, card.text)
        out = approvals.approve(eng, card.approval_id, card.digest)
        assert out.status == "committed", (out.status, out.text)
        assert out.text == "The Manufacturing app is on."
        assert out.data == {"plugin": "manufacturing", "status": "on"}
        with eng.connect() as conn:
            row = conn.execute(select(m.plugin_install).where(
                m.plugin_install.c.name == "manufacturing")).mappings().one()
        assert row["status"] == "installed"
    finally:
        drop_everything(eng)
        eng.dispose()
