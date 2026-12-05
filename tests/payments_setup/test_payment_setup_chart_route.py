"""Set up online payments reaches the chart only through the chart's services: its role check for an account
the settings record, and its insert for the accounts the set-up makes."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service, load_plugins
from erpclaw_payments import payment_setup


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Stark Manufacturing")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _check(engine, fields):
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            return call_service(company_ctx(conn), "payments", "chart.check_role", fields)
        finally:
            tx.rollback()


def _audits(engine, action):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == action)).mappings()]


def test_payments_depends_on_the_chart_and_declares_both_services():
    load_plugins()
    manifest = REGISTRY.plugins["payments"].manifest
    assert "chart" in manifest.depends
    for name in payment_setup.DECLARES["uses"]:
        assert name in manifest.uses
        assert name.partition(".")[0] == "chart"
        assert name in REGISTRY.services
    assert REGISTRY.services["chart.check_role"].effect == "read"


def test_the_chart_role_check_answers_for_a_named_account(books):
    engine, _owner = books
    assert _check(engine, {"account": "1100", "role": " bank "}) == {"number": "1100", "name": "Bank", "role": "bank"}
    for fields, code in (({"account": "1000", "role": "provider_clearing"}, "group_account"),
                         ({"account": "1100", "role": "provider_fees"}, "role_account_mismatch"),
                         ({"account": "1100", "role": "no_such_role"}, "role_unknown"),
                         ({"account": "no such account", "role": "bank"}, "account_unknown")):
        with pytest.raises(Refusal) as got:
            _check(engine, fields)
        assert got.value.code == code, fields


def test_the_made_accounts_go_in_through_the_chart_insert(books):
    engine, owner = books
    card = door.act(engine, "set_up_payments", {}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    inserts = _audits(engine, "insert_accounts")
    assert [json.loads(row["detail"]) for row in inserts] == [{"added": 4}]
    card = door.act(engine, "set_up_payments", {}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert len(_audits(engine, "insert_accounts")) == 1
    assert len(_audits(engine, "set_up_payments")) == 2
