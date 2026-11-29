"""No owner rights — propose and approve the card on the runtime login."""
from sqlalchemy import select

from erpclaw_core import approvals, models as m, plugins
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY


def test_switch_on_as_runtime_login(engine, runtime_login):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "manufacturing")
    runtime = make_engine(runtime_login)
    try:
        card = approvals.propose(runtime, REGISTRY.contracts["switch_on_plugin"], {"plugin": "manufacturing"})
        assert card.status == "card", (card.status, card.text)
        out = approvals.approve(runtime, card.approval_id, card.digest)
        assert out.status == "committed", (out.status, out.text)
        assert out.data == {"plugin": "manufacturing", "status": "on"}
        with engine.connect() as conn:
            row = conn.execute(select(m.plugin_install).where(
                m.plugin_install.c.name == "manufacturing")).mappings().one()
        assert row["status"] == "installed"
    finally:
        runtime.dispose()
