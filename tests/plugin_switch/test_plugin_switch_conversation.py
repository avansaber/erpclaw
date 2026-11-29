"""The same conversation — mfg_bom_save is refused before, allowed after."""
import pytest

from erpclaw_core import approvals, plugins
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY

BOM = {"finished_item": "Motor Housing Unit", "warehouse": "Main Warehouse",
       "lines": [{"component": "Circuit Board", "qty": "1"}, {"component": "Copper Wire", "qty": "2"}]}


def test_bom_refused_before_and_allowed_after_switch_on(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "manufacturing")
    with pytest.raises(Refusal) as exc:
        approvals.propose(engine, REGISTRY.contracts["mfg_bom_save"], BOM)
    assert exc.value.code == "plugin_not_enabled"
    card = approvals.propose(engine, REGISTRY.contracts["switch_on_plugin"], {"plugin": "manufacturing"})
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    try:
        again = approvals.propose(engine, REGISTRY.contracts["mfg_bom_save"], BOM)
    except Refusal as exc:
        assert exc.code != "plugin_not_enabled", exc.code
    else:
        assert again.status == "card", (again.status, again.text)
