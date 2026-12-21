"""File books withdraw a hosted-model consent by an approved card, with the checks of the server books."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, backup, dialect, door
from erpclaw_core import models as m
from erpclaw_core.db import make_engine
from erpclaw_core.hosted_consent import route_for_request
from erpclaw_core.plugins import REGISTRY, load_plugins

from tests.unit.test_sqlite_books_slice import ready_books

ROUTE = ("anthropic", "claude-sonnet-5-5")
ADDRESS = "models.example.test:443"


def _post(engine, action: str, args: dict, owner) -> dict:
    card = door.act(engine, action, args, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card


def _give(engine) -> str:
    """A consent for the route, asked by the card the chat side makes; returns the card's id."""
    card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"], dict(route_for_request(*ROUTE, endpoint=ADDRESS)))
    assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"
    return card.approval_id


def _consents(engine) -> list[tuple[str, str]]:
    c = m.hosted_books_consent
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(select(c.c.status, c.c.approval_id))]


def test_a_card_withdraws_the_consent_and_bad_evidence_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)  # a consent is asked of real books, which take no set day
    load_plugins()
    engine, _url, _cid = ready_books(tmp_path)
    owner = door.person(engine)
    given = _give(engine)
    assert _consents(engine) == [("live", given)]

    # a consent card is no evidence for a withdrawal
    with pytest.raises(ValueError, match="withdrawal evidence is invalid"):
        with engine.begin() as conn:
            dialect.hosted_consent_withdraw(conn, given)
    assert _consents(engine) == [("live", given)]

    done = _post(engine, "withdraw_hosted_consent", {"provider": ROUTE[0], "model": ROUTE[1]}, owner)
    assert _consents(engine) == [("withdrawn", given)]
    with engine.connect() as conn:
        audit = conn.execute(select(m.audit_log.c.actor, m.audit_log.c.approval_id, m.audit_log.c.detail).where(
            m.audit_log.c.action == "hosted_consent_withdrawn")).all()
    assert [tuple(row) for row in audit] == [("owner", done["card_id"], '{"reason": "withdrawn"}')]

    # a used withdrawal card does not end a consent given afterwards
    again = _give(engine)
    with pytest.raises(ValueError, match="withdrawal evidence is invalid"):
        with engine.begin() as conn:
            dialect.hosted_consent_withdraw(conn, done["card_id"])
    assert sorted(_consents(engine)) == sorted([("withdrawn", given), ("live", again)])


def _listed(engine, owner, day: date) -> int:
    """How many withdrawals the audit trail lists for that one day."""
    found = door.act(engine, "list_audit", {"from": day.isoformat(), "to": day.isoformat(),
                                            "action": "hosted_consent_withdrawn"}, owner)
    return found["data"]["count"]


def _withdrawal_day(engine) -> date:
    with engine.connect() as conn:
        return conn.execute(select(m.audit_log.c.at).where(
            m.audit_log.c.action == "hosted_consent_withdrawn")).scalar_one().date()


def _assert_listed_on_its_day(engine) -> None:
    owner = door.person(engine)
    day = _withdrawal_day(engine)
    assert _listed(engine, owner, day) == 1
    assert _listed(engine, owner, day - timedelta(days=1)) == 0


def test_the_audit_trail_lists_a_card_withdrawal_on_its_day(tmp_path, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    load_plugins()
    engine, _url, _cid = ready_books(tmp_path)
    _give(engine)
    _post(engine, "withdraw_hosted_consent", {"provider": ROUTE[0], "model": ROUTE[1]}, door.person(engine))
    _assert_listed_on_its_day(engine)


def test_the_audit_trail_lists_a_restore_withdrawal_on_its_day(tmp_path, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    monkeypatch.setenv("ERPCLAW_HOME", str(tmp_path / "home"))
    load_plugins()
    engine, _url, _cid = ready_books(tmp_path)
    given = _give(engine)
    backup.backup(engine, tmp_path / "b")
    backup.restore(tmp_path / "b", backup.NewSqliteFile(tmp_path / "restored.db"))
    restored = make_engine("sqlite:///" + str(tmp_path / "restored.db"))
    try:
        assert _consents(restored) == [("withdrawn", given)]
        _assert_listed_on_its_day(restored)
    finally:
        restored.dispose()
