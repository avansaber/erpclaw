"""The bulk insert service: rows land with no role, or with a role the chart's role check takes."""
from __future__ import annotations

from sqlalchemy import func, select

from conftest import file_books

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

import caller_plugin
from service_plugins import install


def test_insert_two_rows_without_a_role(engine, monkeypatch):
    engine = file_books(engine)
    cid = create_company(engine, f"Insert co {new_id()[:8]}")
    install(monkeypatch, engine, caller_plugin.plugin())
    card = approvals.propose(engine, REGISTRY.contracts["chart_insert_run"], {"rows": [
        {"number": "1520", "name": "Lathe", "parent": "1000"},
        {"number": "1521", "name": "Press", "parent": "1000"}]}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    assert out.data["added"] == 2
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.account).where(
            m.account.c.company_id == cid, m.account.c.number.in_(["1520", "1521"]))).scalar_one() == 2


def test_insert_row_with_a_role(engine, monkeypatch):
    engine = file_books(engine)
    cid = create_company(engine, f"Insert role co {new_id()[:8]}")
    install(monkeypatch, engine, caller_plugin.plugin())
    card = approvals.propose(engine, REGISTRY.contracts["chart_insert_run"], {"rows": [
        {"number": "1520", "name": "Savings", "parent": "1000", "role": "bank"}]}, company_id=cid)
    assert card.status == "card", (card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    with engine.connect() as conn:
        assert conn.execute(select(m.account.c.account_type).where(
            m.account.c.company_id == cid, m.account.c.number == "1520")).scalar_one() == "bank"
