"""An unknown name and an already-on plugin are refusals with the off plugins as choices."""
import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import approvals, setup
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY


def test_unknown_plugin_and_already_on():
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        card = approvals.propose(eng, REGISTRY.contracts["set_up_company"],
                                 {"name": "Stark Manufacturing", "currency": "USD",
                                  "fiscal_year_start_month": 1, "date_order": "MDY", "time_zone": "UTC"})
        assert approvals.approve(eng, card.approval_id, card.digest).status == "committed"
        with pytest.raises(Refusal) as exc:
            approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "payroll"})
        assert exc.value.code == "plugin_unknown"
        assert exc.value.message == "ERPClaw has no app called payroll."
        assert exc.value.data["field"] == "plugin"
        off = {c["ref"] for c in exc.value.data["choices"]}
        assert {"manufacturing", "email", "email_folder"} <= off
        assert "sales" not in off and "stock" not in off
        with pytest.raises(Refusal) as exc:
            approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "sales"})
        assert exc.value.code == "plugin_already_on"
        assert exc.value.message == "Sales is already switched on."
        assert {c["ref"] for c in exc.value.data["choices"]} == off
        with pytest.raises(Refusal) as exc:
            approvals.propose(eng, REGISTRY.contracts["switch_on_plugin"], {"plugin": "core"})
        assert exc.value.code == "plugin_is_core"
        assert exc.value.message == "The core of ERPClaw is always on."
        assert {c["ref"] for c in exc.value.data["choices"]} == off
    finally:
        drop_everything(eng)
        eng.dispose()
