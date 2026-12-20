"""Before approval only the approval table changes; a declined card changes no status."""
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import approvals, models as m, setup
from erpclaw_core.plugins import REGISTRY


def test_only_approval_row_before_approval_and_decline_changes_no_status():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                                 {"name": "Stark Manufacturing", "currency": "USD",
                                  "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
        assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
        before = snapshot(eng)
        card = approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "manufacturing"})
        assert card.status == "card"
        assert set(changes(before, snapshot(eng))) == {"approval"}
        out = approvals.decline(eng, card.approval_id)
        assert out.status == "declined", (out.status, out.text)
        with eng.connect() as conn:
            decision = conn.scalar(select(m.approval.c.status).where(m.approval.c.id == card.approval_id))
            assert decision == "declined"
            row = conn.execute(select(m.plugin_install).where(
                m.plugin_install.c.name == "manufacturing")).mappings().one()
        assert row["status"] == "disabled"
    finally:
        drop_everything(eng)
        eng.dispose()
