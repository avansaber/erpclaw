"""A plugin whose dependency is off, and a second mail connector, are refused."""
import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, plugins, setup
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY


def test_dependency_off_and_second_mail_connector():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                                 {"name": "Stark Manufacturing", "currency": "USD",
                                  "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
        assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
        with eng.begin() as conn:
            plugins.disable_plugin(conn, "stock")
        with pytest.raises(Refusal) as exc:
            approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "manufacturing"})
        assert exc.value.code == "plugin_dependency"
        with eng.begin() as conn:
            plugins.enable_plugin(conn, "stock")
        folder = approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "email_folder"})
        assert folder.status == "card", (folder.status, folder.text)
        assert approvals.approve(eng, folder.approval_id, folder.digest).status == "committed"
        with pytest.raises(Refusal) as exc:
            approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "email"})
        assert exc.value.code == "message_connector_installed"
    finally:
        drop_everything(eng)
        eng.dispose()
